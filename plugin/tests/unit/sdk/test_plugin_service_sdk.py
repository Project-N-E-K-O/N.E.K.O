from __future__ import annotations

from types import SimpleNamespace

import httpx2 as httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from plugin.sdk.plugin import PluginServiceFacade, service as sdk_service
from plugin.sdk.plugin.service import (
    LISTEN_PERMISSION,
    ManagedAsgiServer,
    SERVICE_TOKEN_HEADER,
    TokenAuthAsgiMiddleware,
    collect_service_provider_names,
    find_asgi_provider,
)
from plugin.sdk.shared.permissions.state import PermissionState

pytestmark = pytest.mark.plugin_unit


def _make_demo_app() -> Starlette:
    async def hello(request):
        return JSONResponse({
            "root_path": request.scope.get("root_path", ""),
            "path": request.url.path,
            "query": request.url.query,
        })

    async def ws_echo(ws: WebSocket):
        await ws.accept()
        msg = await ws.receive_text()
        await ws.send_text(f"echo:{msg}")
        await ws.close(code=1000)

    return Starlette(
        routes=[
            Route("/hello", hello, methods=["GET"]),
            WebSocketRoute("/ws", ws_echo),
        ]
    )


def test_asgi_decorator_and_collection_helpers() -> None:
    class DemoPlugin:
        @sdk_service.asgi()
        def create_app(self):
            return _make_demo_app()

        def helper(self) -> None:
            pass

    inst = DemoPlugin()
    assert collect_service_provider_names(DemoPlugin) == ["create_app"]
    provider = find_asgi_provider(inst)
    assert provider is not None
    assert provider.__name__ == "create_app"


@pytest.mark.asyncio
async def test_token_auth_asgi_middleware_http_and_root_path() -> None:
    inner = _make_demo_app()
    wrapped = TokenAuthAsgiMiddleware(
        inner,
        expected_token="secret-123",
        root_path="/plugin/demo/service",
    )

    transport = httpx.ASGITransport(app=wrapped)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.get("/hello")
        assert denied.status_code == 403

        wrong = await client.get("/hello", headers={SERVICE_TOKEN_HEADER: "wrong"})
        assert wrong.status_code == 403

        ok = await client.get("/hello", headers={SERVICE_TOKEN_HEADER: "secret-123"})
        assert ok.status_code == 200
        assert ok.json()["root_path"] == "/plugin/demo/service"

        # Existing non-empty root_path is preserved rather than overwritten.
        scope_app = TokenAuthAsgiMiddleware(inner, expected_token="secret-123", root_path="/new")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=scope_app, root_path="/existing"),
            base_url="http://test",
        ) as subclient:
            kept = await subclient.get("/hello", headers={SERVICE_TOKEN_HEADER: "secret-123"})
            assert kept.status_code == 200
            assert kept.json()["root_path"] == "/existing"


@pytest.mark.asyncio
async def test_token_auth_asgi_middleware_websocket_rejects_bad_token() -> None:
    wrapped = TokenAuthAsgiMiddleware(_make_demo_app(), expected_token="secret-ws")
    sent: list[dict] = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(msg: dict):
        sent.append(msg)

    await wrapped({"type": "websocket", "path": "/ws", "headers": []}, receive, send)
    assert sent == [{"type": "websocket.close", "code": 4403, "reason": "Forbidden"}]


@pytest.mark.asyncio
async def test_token_auth_asgi_middleware_restores_forwarded_host_scheme_and_mount_path() -> None:
    async def target(request):
        return JSONResponse({
            "request_url": str(request.url),
            "url": str(request.url_for("target")),
        })

    async def items(request):
        return JSONResponse({
            "request_url": str(request.url),
            "url_for": str(request.url_for("items")),
        })

    app = Starlette(
        routes=[
            Route("/target", target, name="target", methods=["GET"]),
            Route("/items/", items, name="items", methods=["GET"]),
        ]
    )
    wrapped = TokenAuthAsgiMiddleware(
        app,
        expected_token="secret-fwd",
        root_path="/plugin/demo/service",
    )

    transport = httpx.ASGITransport(app=wrapped)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:50001") as client:
        ok = await client.get(
            "/target",
            headers={
                SERVICE_TOKEN_HEADER: "secret-fwd",
                "X-Forwarded-Host": "neko.example.com:8443, internal.proxy",
                "X-Forwarded-Proto": "https, http",
            },
        )
        assert ok.status_code == 200
        assert ok.json() == {
            "request_url": "https://neko.example.com:8443/plugin/demo/service/target",
            "url": "https://neko.example.com:8443/plugin/demo/service/target",
        }

        # Starlette redirect_slashes (/items -> /items/) preserves the full /plugin/demo/service prefix.
        slash_redirect = await client.get(
            "/items",
            headers={
                SERVICE_TOKEN_HEADER: "secret-fwd",
                "X-Forwarded-Host": "neko.example.com:8443",
                "X-Forwarded-Proto": "https",
            },
        )
        assert slash_redirect.status_code == 307
        assert slash_redirect.headers["location"] == "https://neko.example.com:8443/plugin/demo/service/items/"

        items_ok = await client.get(
            "/items/",
            headers={
                SERVICE_TOKEN_HEADER: "secret-fwd",
                "X-Forwarded-Host": "neko.example.com:8443",
                "X-Forwarded-Proto": "https",
            },
        )
        assert items_ok.status_code == 200
        assert items_ok.json() == {
            "request_url": "https://neko.example.com:8443/plugin/demo/service/items/",
            "url_for": "https://neko.example.com:8443/plugin/demo/service/items/",
        }

        for bad_host in ("evil.com/path", "user@evil.com", "bad host", "bad.host:99999"):
            bad = await client.get(
                "/target",
                headers={
                    SERVICE_TOKEN_HEADER: "secret-fwd",
                    "X-Forwarded-Host": bad_host,
                    "X-Forwarded-Proto": "https",
                },
            )
            assert bad.status_code == 200
            assert bad.json()["url"] == "https://127.0.0.1:50001/plugin/demo/service/target"

    seen_ws_scopes: list[dict] = []

    async def ws_capture(scope, receive, send):
        seen_ws_scopes.append(scope)

    ws_wrapped = TokenAuthAsgiMiddleware(
        ws_capture,
        expected_token="secret-fwd",
        root_path="/plugin/demo/service",
    )

    async def noop_receive():
        return {"type": "websocket.connect"}

    async def noop_send(_msg: dict):
        return None

    await ws_wrapped(
        {
            "type": "websocket",
            "scheme": "ws",
            "path": "/ws",
            "raw_path": b"/ws",
            "headers": [
                (b"host", b"127.0.0.1:50001"),
                (b"x-neko-plugin-token", b"secret-fwd"),
                (b"x-forwarded-host", b"neko.example.com:8443"),
                (b"x-forwarded-proto", b"https"),
            ],
        },
        noop_receive,
        noop_send,
    )
    assert len(seen_ws_scopes) == 1
    assert seen_ws_scopes[0]["scheme"] == "wss"
    assert seen_ws_scopes[0]["root_path"] == "/plugin/demo/service"
    assert seen_ws_scopes[0]["path"] == "/plugin/demo/service/ws"
    assert seen_ws_scopes[0]["raw_path"] == b"/plugin/demo/service/ws"
    ws_headers = dict(seen_ws_scopes[0]["headers"])
    assert ws_headers[b"host"] == b"neko.example.com:8443"
    assert b"x-neko-plugin-token" not in ws_headers


@pytest.mark.asyncio
async def test_managed_asgi_server_starts_serves_and_stops() -> None:
    server = ManagedAsgiServer(
        _make_demo_app(),
        plugin_id="demo_plugin",
        expected_token="tok-loopback",
        root_path="/plugin/demo_plugin/service",
    )
    port = server.start(timeout=5.0)
    try:
        assert 1 <= port <= 65535
        async with httpx.AsyncClient(trust_env=False) as client:
            unauth = await client.get(f"http://127.0.0.1:{port}/hello")
            assert unauth.status_code == 403
            ok = await client.get(
                f"http://127.0.0.1:{port}/hello?x=1",
                headers={SERVICE_TOKEN_HEADER: "tok-loopback"},
            )
            assert ok.status_code == 200
            assert ok.json() == {
                "root_path": "/plugin/demo_plugin/service",
                "path": "/plugin/demo_plugin/service/hello",
                "query": "x=1",
            }
    finally:
        server.stop()


@pytest.mark.asyncio
async def test_service_facade_bind_port_and_permission_gate() -> None:
    sent_ipc: list[dict] = []

    class FakePermissions:
        def __init__(self, status: str) -> None:
            self._status = status

        def get(self, perm: str):
            assert perm == LISTEN_PERMISSION
            return PermissionState(self._status, background=False, enforced=False)  # type: ignore[arg-type]

    class FakePlugin:
        plugin_id = "demo"

        def __init__(self, ctx) -> None:
            self.ctx = ctx
            self.logger = SimpleNamespace(info=lambda *a, **kw: None)
            self.service = PluginServiceFacade(self)

        def _notify_host_comm(self, payload: dict) -> None:
            sent_ipc.append(payload)

        @sdk_service.asgi()
        def build_app(self):
            return _make_demo_app()

    # 1. bind_port validates enabled + range and notifies host.
    ctx_ok = SimpleNamespace(
        _service_enabled=True,
        _service_websocket=True,
        _service_token="tok-abc",
        _service_host_base_url="http://127.0.0.1:48916",
        _service_public_path="/plugin/demo/service",
        _service_permission_checks_disabled=False,
        permissions=FakePermissions("granted"),
    )
    plugin_ok = FakePlugin(ctx_ok)
    assert plugin_ok.service.enabled is True
    assert plugin_ok.service.websocket_enabled is True
    assert plugin_ok.service.public_path == "/plugin/demo/service/"
    assert plugin_ok.service.url == "http://127.0.0.1:48916/plugin/demo/service/"
    with pytest.raises(ValueError):
        plugin_ok.service.bind_port(0)
    plugin_ok.service.bind_port(18080)
    assert plugin_ok.service.local_port == 18080
    assert sent_ipc == [{
        "type": "SERVICE_PORT_UPDATE",
        "plugin_id": "demo",
        "port": 18080,
        "token": "tok-abc",
    }]

    # 2. Denied listen permission blocks managed ASGI startup.
    ctx_denied = SimpleNamespace(
        _service_enabled=True,
        _service_websocket=False,
        _service_token="tok-denied",
        _service_host_base_url="",
        _service_public_path="",
        _service_permission_checks_disabled=False,
        permissions=FakePermissions("denied"),
    )
    plugin_denied = FakePlugin(ctx_denied)
    assert await plugin_denied.service._start_managed_asgi_if_declared() is None
    assert plugin_denied.service.local_port is None

    # 3. Master switch overrides denied listen permission cleanly.
    ctx_override = SimpleNamespace(
        _service_enabled=True,
        _service_websocket=False,
        _service_token="tok-override",
        _service_host_base_url="",
        _service_public_path="",
        _service_permission_checks_disabled=True,
        permissions=FakePermissions("denied"),
    )
    plugin_override = FakePlugin(ctx_override)
    port = await plugin_override.service._start_managed_asgi_if_declared()
    try:
        assert isinstance(port, int) and 1 <= port <= 65535
    finally:
        plugin_override.service._stop_managed_asgi()

    # 4. bind_port raises RuntimeError when [plugin.service].enabled = false.
    ctx_disabled = SimpleNamespace(
        _service_enabled=False,
        _service_websocket=False,
        _service_token="",
        _service_host_base_url="",
        _service_public_path="",
        _service_permission_checks_disabled=False,
        permissions=FakePermissions("granted"),
    )
    plugin_disabled = FakePlugin(ctx_disabled)
    with pytest.raises(RuntimeError):
        plugin_disabled.service.bind_port(18081)


def test_neko_plugin_base_service_allows_third_party_attribute_override() -> None:
    from plugin.sdk.plugin.base import NekoPluginBase

    class LegacyThirdPartyPlugin(NekoPluginBase):
        def __init__(self, ctx) -> None:
            super().__init__(ctx)
            self.service = "legacy-domain-object"

    class ServicePlugin(NekoPluginBase):
        pass

    ctx = SimpleNamespace(logger=SimpleNamespace(info=lambda *a, **kw: None))
    legacy = LegacyThirdPartyPlugin(ctx)
    assert legacy.service == "legacy-domain-object"

    svc_plugin = ServicePlugin(ctx)
    assert isinstance(svc_plugin.service, PluginServiceFacade)
    assert svc_plugin.service is svc_plugin.service


@pytest.mark.asyncio
async def test_token_middleware_strips_token_and_head_returns_empty_body() -> None:
    seen_headers: list[list[bytes]] = []

    async def raw_app(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        seen_headers.append([k.lower() for k, _v in scope.get("headers", [])])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})

    wrapped = TokenAuthAsgiMiddleware(raw_app, expected_token="strip-me", root_path="/plugin/demo/service")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=wrapped), base_url="http://test") as client:
        ok = await client.get("/x", headers={SERVICE_TOKEN_HEADER: "strip-me", "X-Other": "keep"})
        assert ok.status_code == 200
        assert b"x-neko-plugin-token" not in seen_headers[-1]
        assert b"x-other" in seen_headers[-1]

        head_denied = await client.head("/x")
        assert head_denied.status_code == 403
        assert head_denied.content == b""


@pytest.mark.asyncio
async def test_managed_asgi_server_raw_lifespan_double_start_failure_and_force_exit() -> None:
    import asyncio
    from starlette.responses import StreamingResponse

    async def failing_lifespan_app(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.failed", "message": "boom"})
            return

    failing_server = ManagedAsgiServer(
        failing_lifespan_app,
        plugin_id="fail_demo",
        expected_token="tok-fail",
    )
    with pytest.raises(RuntimeError):
        failing_server.start(timeout=5.0)
    failing_server.stop()

    async def slow_stream(_request):
        async def gen():
            yield b"start\n"
            await asyncio.sleep(30)

        return StreamingResponse(gen(), media_type="text/plain")

    raw_starlette = Starlette(routes=[Route("/slow", slow_stream, methods=["GET"])])
    server = ManagedAsgiServer(raw_starlette, plugin_id="slow_demo", expected_token="tok-slow")
    port = server.start(timeout=5.0)
    assert server.start(timeout=1.0) == port
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            async with client.stream(
                "GET",
                f"http://127.0.0.1:{port}/slow",
                headers={SERVICE_TOKEN_HEADER: "tok-slow"},
            ) as resp:
                assert resp.status_code == 200
                chunk = await resp.aiter_bytes().__anext__()
                assert chunk == b"start\n"
                assert server.stop(timeout=2.0) is True
    finally:
        server.stop()

    # If a previous managed server thread fails to exit during stop(), facade rejects duplicate start.
    stuck_fake = SimpleNamespace(is_alive=lambda: True)

    class _FacadePlugin:
        plugin_id = "stuck_demo"

        def __init__(self) -> None:
            self.ctx = SimpleNamespace(_service_enabled=True, _service_token="tok-stuck")
            self.logger = SimpleNamespace(info=lambda *a, **kw: None)
            self.service = PluginServiceFacade(self)
            self.service._unstopped_server = stuck_fake  # type: ignore[assignment]

        @sdk_service.asgi()
        def app_factory(self):
            return _make_demo_app()

    with pytest.raises(RuntimeError):
        await _FacadePlugin().service._start_managed_asgi_if_declared()


@pytest.mark.asyncio
async def test_facade_bind_port_stops_superseded_managed_server_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading
    from plugin.sdk.plugin.service import ManagedAsgiServer, PluginServiceFacade

    # If bind_port() replaces the pending managed server before start() finishes,
    # the superseded server must be stopped and the external port preserved.
    class _SlowReplacePlugin:
        plugin_id = "replace_demo"

        def __init__(self) -> None:
            self.ctx = SimpleNamespace(_service_enabled=True, _service_token="tok-replace")
            self.logger = SimpleNamespace(info=lambda *a, **kw: None)
            self.service = PluginServiceFacade(self)
            self.emitted: list[dict] = []

        def _notify_host_comm(self, msg: dict) -> None:
            self.emitted.append(msg)

        @sdk_service.asgi()
        def slow_factory(self):
            return _make_demo_app()

    slow_plugin = _SlowReplacePlugin()
    entered_start = threading.Event()
    allow_start_finish = threading.Event()
    created_servers: list[ManagedAsgiServer] = []
    orig_start = ManagedAsgiServer.start

    def _wrapped_start(self_srv: ManagedAsgiServer, *, timeout: float = 10.0) -> int:
        if self_srv._plugin_id == "replace_demo":
            created_servers.append(self_srv)
            entered_start.set()
            allow_start_finish.wait(timeout=3.0)
        return orig_start(self_srv, timeout=timeout)

    monkeypatch.setattr(ManagedAsgiServer, "start", _wrapped_start)
    start_task = asyncio.create_task(slow_plugin.service._start_managed_asgi_if_declared())
    assert await asyncio.to_thread(entered_start.wait, 3.0)
    slow_plugin.service.bind_port(29456)
    allow_start_finish.set()
    res_port = await start_task
    assert res_port is None
    assert slow_plugin.service.local_port == 29456
    assert len(created_servers) == 1
    assert not created_servers[0].is_alive()


@pytest.mark.asyncio
async def test_find_asgi_provider_skips_cached_property_and_sync_respects_startup_ok() -> None:
    from functools import cached_property
    from plugin.sdk.plugin.service import PluginServiceFacade, find_asgi_provider

    evaluated = {"count": 0}

    class _PluginWithCachedProp:
        plugin_id = "cached_demo"

        def __init__(self) -> None:
            self.ctx = SimpleNamespace(
                _service_enabled=True,
                _service_token="tok-cached",
                _service_startup_ok=False,
                _service_permission_checks_disabled=False,
                permissions=SimpleNamespace(get=lambda _p: SimpleNamespace(status="granted")),
            )
            self.logger = SimpleNamespace(info=lambda *a, **kw: None)
            self.service = PluginServiceFacade(self)

        @cached_property
        def expensive_resource(self) -> str:
            evaluated["count"] += 1
            return "opened"

        @sdk_service.asgi()
        def make_app(self):
            return _make_demo_app()

    plug = _PluginWithCachedProp()
    provider = find_asgi_provider(plug)
    assert provider is not None
    assert evaluated["count"] == 0

    # Failed startup (_service_startup_ok=False) must NOT start ASGI on subsequent PERMISSIONS_UPDATE.
    await plug.service._sync_permission_state()
    assert plug.service.local_port is None

    # Once startup succeeded (_service_startup_ok=True), _sync_permission_state starts the service cleanly.
    plug.ctx._service_startup_ok = True
    await plug.service._sync_permission_state()
    try:
        assert plug.service.local_port is not None
    finally:
        plug.service._stop_managed_asgi()
