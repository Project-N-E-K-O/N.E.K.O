from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI, Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.testclient import TestClient

from plugin.core.service_proxy_registry import plugin_service_registry
from plugin.sdk.plugin.service import LISTEN_PERMISSION, ManagedAsgiServer, SERVICE_TOKEN_HEADER
from plugin.sdk.shared.permissions.state import PermissionState
from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes import plugin_service_proxy as proxy_module
from plugin.server.routes.plugin_ui import router as plugin_ui_router

pytestmark = pytest.mark.plugin_unit


def _make_upstream_app(*, port_holder: dict[str, int]) -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def root(request: Request):
        return {
            "path": request.url.path,
            "query": request.url.query,
            "root_path": request.scope.get("root_path", ""),
            "prefix": request.headers.get("x-forwarded-prefix", ""),
            "token_present": bool(request.headers.get(SERVICE_TOKEN_HEADER.lower())),
            "cookie": request.headers.get("cookie"),
            "authorization": request.headers.get("authorization"),
            "csrf": request.headers.get("x-csrf-token"),
            "custom_header": request.headers.get("x-app-custom"),
        }

    @app.post("/echo")
    async def echo_post(request: Request):
        body = await request.body()
        return Response(
            content=body,
            media_type="application/octet-stream",
            headers={
                "X-Custom-Out": "preserved",
                "Set-Cookie": "upstream=bad; Path=/",
            },
        )

    @app.api_route("/item/{item_id}", methods=["PUT", "PATCH", "DELETE"])
    async def mutate_item(item_id: str, request: Request):
        body = await request.body()
        return {"method": request.method, "item_id": item_id, "body": body.decode("utf-8")}

    @app.api_route("/range", methods=["GET", "HEAD"])
    async def range_endpoint(request: Request, range_header: str | None = Header(default=None, alias="Range")):
        data = b"0123456789abcdef"
        if request.method == "HEAD":
            return Response(
                status_code=200,
                headers={"Accept-Ranges": "bytes", "Content-Length": str(len(data)), "ETag": '"v1"'},
            )
        if range_header == "bytes=0-3":
            return Response(
                content=data[:4],
                status_code=206,
                media_type="application/octet-stream",
                headers={"Content-Range": f"bytes 0-3/{len(data)}", "Accept-Ranges": "bytes"},
            )
        if request.headers.get("if-none-match") == '"v1"':
            return Response(status_code=304, headers={"ETag": '"v1"'})
        return Response(content=data, media_type="application/octet-stream", headers={"ETag": '"v1"'})

    @app.get("/redirect/internal")
    async def redirect_internal():
        return RedirectResponse(url=f"http://127.0.0.1:{port_holder['port']}/next/page?step=2", status_code=302)

    @app.get("/redirect/relative")
    async def redirect_relative():
        return RedirectResponse(url="/login?next=/app", status_code=302)

    @app.get("/reports//daily")
    async def empty_segment_path(request: Request):
        return {"raw_path": request.scope.get("raw_path", b"").decode("latin-1")}

    @app.get("/spoof-csrf-trailer")
    async def spoof_csrf_trailer():
        return JSONResponse(
            {"detail": {"error_code": "csrf_validation_failed", "csrf_failure": "token"}},
            status_code=403,
            headers={"X-CSRF-Failure": "token", "Trailer": "X-Digest"},
        )

    @app.get("/redirect/url_for")
    async def redirect_url_for(request: Request):
        return RedirectResponse(url=str(request.url_for("range_endpoint")), status_code=302)

    @app.get("/slash-items/")
    async def slash_items(request: Request):
        return {"url": str(request.url), "url_for": str(request.url_for("slash_items"))}

    @app.get("/no-content")
    async def no_content():
        return Response(status_code=204)

    @app.get("/redirect/external")
    async def redirect_external():
        return RedirectResponse(url="https://accounts.example.com/oauth/authorize?client=neko", status_code=302)

    @app.get("/events")
    async def sse_events(request: Request, hold_open: int = 0):
        async def gen():
            yield b"data: hello\n\n"
            if hold_open:
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    return
            yield b"data: bye\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/broken-stream")
    async def broken_stream():
        async def gen():
            yield b"first-chunk\n"
            raise RuntimeError("upstream mid-stream failure")

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/broken-sse")
    async def broken_sse():
        async def gen():
            yield b"data: first-event\n\n"
            raise RuntimeError("upstream sse failure")

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.websocket("/ws/echo")
    async def ws_echo(ws: WebSocket):
        subprotocol = ws.headers.get("sec-websocket-protocol")
        await ws.accept(subprotocol=subprotocol.split(",")[0].strip() if subprotocol else None)
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("text") is not None:
                    await ws.send_text(f"text:{msg['text']}")
                elif msg.get("bytes") is not None:
                    await ws.send_bytes(b"bin:" + msg["bytes"])
        except WebSocketDisconnect:
            pass

    return app


def _make_gateway_app(*, with_middleware: bool = True) -> FastAPI:
    from plugin.server.http_app import build_plugin_server_app

    return build_plugin_server_app(manage_lifecycle=False)


@pytest.fixture
def live_service(monkeypatch: pytest.MonkeyPatch):
    permission_state = {"status": "granted", "checks_off": False}
    port_holder = {"port": 0}
    upstream_app = _make_upstream_app(port_holder=port_holder)
    token = plugin_service_registry.issue("demo", lambda: True, websocket_enabled=True)
    server = ManagedAsgiServer(
        upstream_app,
        plugin_id="demo",
        expected_token=token,
        root_path="/plugin/demo/service",
    )
    port = server.start(timeout=5.0)
    port_holder["port"] = port
    plugin_service_registry.bind_port("demo", token, port)

    monkeypatch.setattr(
        "plugin.core.capability_policy.checks_disabled",
        lambda: permission_state["checks_off"],
    )
    monkeypatch.setattr(
        "plugin.server.application.plugins.permission_service.resolved_states",
        lambda pid, *, read=True: (
            1,
            {LISTEN_PERMISSION: PermissionState(permission_state["status"], background=False, enforced=False)},
            False,
        ),
    )

    try:
        yield {
            "plugin_id": "demo",
            "token": token,
            "port": port,
            "permission_state": permission_state,
        }
    finally:
        plugin_service_registry.revoke(token)
        server.stop()


def test_http_forwarding_streaming_range_etag_head_headers_and_redirects(live_service) -> None:
    app = _make_gateway_app(with_middleware=True)
    origin = "http://127.0.0.1:48916"
    headers = {
        "Origin": origin,
        "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN,
        "Cookie": "session=abc",
        "Authorization": "Bearer secret",
        "X-Neko-Plugin-Token": "forged-token",
        "X-App-Custom": "hello",
    }

    grant = plugin_service_registry.resolve("demo")
    assert grant is not None
    filtered = proxy_module._filter_request_headers(
        {
            **headers,
            "X-Forwarded-For": "10.0.0.1",
            "Forwarded": "for=10.0.0.1",
            "X-Real-IP": "10.0.0.1",
            "X-Neko-Internal-Service": "spoof",
        },
        plugin_id="demo",
        grant=grant,
        scheme="http",
    )
    filtered_keys = {k.lower() for k, _v in filtered}
    assert "x-forwarded-for" not in filtered_keys
    assert "forwarded" not in filtered_keys
    assert "x-real-ip" not in filtered_keys
    assert "x-neko-internal-service" not in filtered_keys

    # Direct loopback call to upstream without valid service token is rejected (403); HEAD returns empty body.
    with httpx.Client(trust_env=False) as direct:
        unauth = direct.get(f"http://127.0.0.1:{live_service['port']}/")
        assert unauth.status_code == 403
        unauth_head = direct.head(f"http://127.0.0.1:{live_service['port']}/")
        assert unauth_head.status_code == 403
        assert unauth_head.content == b""

    with TestClient(app, base_url=origin, client=("127.0.0.1", 50000)) as client:
        # Un-slashed GET/HEAD return a relative 307 to /service/ preserving query; inner app stays protected.
        r_no_slash_get = client.get("/plugin/demo/service?x=1", headers=headers, follow_redirects=False)
        assert r_no_slash_get.status_code == 307
        assert r_no_slash_get.headers.get("location") == "/plugin/demo/service/?x=1"
        r_no_slash_head = client.head("/plugin/demo/service?x=1", headers=headers, follow_redirects=False)
        assert r_no_slash_head.status_code == 307
        assert r_no_slash_head.headers.get("location") == "/plugin/demo/service/?x=1"

        # Following redirect or calling /service/ hits upstream cleanly; inner app does NOT see internal token.
        r_root = client.get("/plugin/demo/service?foo=bar", headers=headers)
        assert r_root.status_code == 200
        assert r_root.json() == {
            "path": "/plugin/demo/service/",
            "query": "foo=bar",
            "root_path": "/plugin/demo/service",
            "prefix": "/plugin/demo/service",
            "token_present": False,
            "cookie": None,
            "authorization": None,
            "csrf": None,
            "custom_header": "hello",
        }
        assert r_root.headers.get("X-Content-Type-Options") == "nosniff"
        assert r_root.headers.get("X-Frame-Options") == "SAMEORIGIN"

        r_slash = client.get("/plugin/demo/service/", headers=headers, follow_redirects=False)
        assert r_slash.status_code == 200
        assert r_slash.json()["path"] == "/plugin/demo/service/"

        # FastAPI redirect_slashes (/slash-items -> /slash-items/) preserves /plugin/demo/service prefix under X-Forwarded-Host.
        r_auto_slash = client.get("/plugin/demo/service/slash-items", headers=headers, follow_redirects=False)
        assert r_auto_slash.status_code == 307
        assert r_auto_slash.headers.get("location") == f"{origin}/plugin/demo/service/slash-items/"
        r_auto_slash_ok = client.get("/plugin/demo/service/slash-items/", headers=headers, follow_redirects=False)
        assert r_auto_slash_ok.status_code == 200
        assert r_auto_slash_ok.json() == {
            "url": f"{origin}/plugin/demo/service/slash-items/",
            "url_for": f"{origin}/plugin/demo/service/slash-items/",
        }

        # Streaming POST body + response header preservation + Set-Cookie stripping.
        r_post = client.post("/plugin/demo/service/echo", content=b"stream-payload", headers=headers)
        assert r_post.status_code == 200
        assert r_post.content == b"stream-payload"
        assert r_post.headers.get("X-Custom-Out") == "preserved"
        assert "set-cookie" not in {k.lower() for k in r_post.headers.keys()}

        # PUT/PATCH/DELETE work identically through PluginPageMutationGuardedRoute.
        for method in ("put", "patch", "delete"):
            res = client.request(
                method.upper(),
                "/plugin/demo/service/item/42",
                content=b"ok",
                headers=headers,
            )
            assert res.status_code == 200
            assert res.json() == {"method": method.upper(), "item_id": "42", "body": "ok"}

        # HEAD, Range/206, ETag/304, and 204 No Content.
        r_head = client.head("/plugin/demo/service/range", headers=headers)
        assert r_head.status_code == 200
        assert r_head.headers.get("Accept-Ranges") == "bytes"
        assert r_head.headers.get("Content-Length") == "16"

        r_range = client.get("/plugin/demo/service/range", headers={**headers, "Range": "bytes=0-3"})
        assert r_range.status_code == 206
        assert r_range.content == b"0123"
        assert r_range.headers.get("Content-Range") == "bytes 0-3/16"

        r_304 = client.get("/plugin/demo/service/range", headers={**headers, "If-None-Match": '"v1"'})
        assert r_304.status_code == 304

        r_204 = client.get("/plugin/demo/service/no-content", headers=headers)
        assert r_204.status_code == 204

        # Redirect Location rewrite (internal rewritten; url_for() does not double-prefix; external untouched).
        r_redir_int = client.get("/plugin/demo/service/redirect/internal", headers=headers, follow_redirects=False)
        assert r_redir_int.status_code == 302
        assert r_redir_int.headers.get("location") == "/plugin/demo/service/next/page?step=2"

        r_redir_url_for = client.get("/plugin/demo/service/redirect/url_for", headers=headers, follow_redirects=False)
        assert r_redir_url_for.status_code == 302
        assert r_redir_url_for.headers.get("location") == f"{origin}/plugin/demo/service/range"

        r_redir_ext = client.get("/plugin/demo/service/redirect/external", headers=headers, follow_redirects=False)
        assert r_redir_ext.status_code == 302
        assert r_redir_ext.headers.get("location") == "https://accounts.example.com/oauth/authorize?client=neko"

        # Relative Location redirects rewrite inside service prefix; empty path segments preserved; Trailer/X-CSRF-Failure stripped.
        r_redir_rel = client.get("/plugin/demo/service/redirect/relative", headers=headers, follow_redirects=False)
        assert r_redir_rel.status_code == 302
        assert r_redir_rel.headers.get("location") == "/plugin/demo/service/login?next=/app"

        r_empty_seg = client.get("/plugin/demo/service/reports//daily", headers=headers)
        assert r_empty_seg.status_code == 200
        assert r_empty_seg.json()["raw_path"] == "/plugin/demo/service/reports//daily"

        r_spoof = client.get("/plugin/demo/service/spoof-csrf-trailer", headers=headers)
        assert r_spoof.status_code == 403
        assert "x-csrf-failure" not in {k.lower() for k in r_spoof.headers.keys()}
        assert "trailer" not in {k.lower() for k in r_spoof.headers.keys()}

        # Subsequent request after upstream Set-Cookie does NOT replay cookie from shared client jar.
        r_after_cookie = client.get("/plugin/demo/service", headers=headers)
        assert r_after_cookie.status_code == 200
        assert r_after_cookie.json()["cookie"] is None

        # Invalid path traversal rejected before forwarding.
        r_bad = client.get("/plugin/demo/service/..%5csecret", headers=headers)
        assert r_bad.status_code == 400

        # Helper JS route serves window.NekoPluginService with cache-control headers from _FrontendCacheHeadersMiddleware.
        r_js = client.get("/plugin-ui-sdk/service.js")
        assert r_js.status_code == 200
        assert "NekoPluginService" in r_js.text


def test_outer_security_permission_gate_and_unavailable_states(
    live_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _make_gateway_app()
    origin = "http://127.0.0.1:48916"
    perm = live_service["permission_state"]

    with TestClient(app, base_url=origin, client=("127.0.0.1", 50000)) as client:
        # Cross-site background fetch & same-site subresource rejected; top-level document navigation allowed; iframe navigate (clickjacking) rejected.
        r_bg_cross = client.get(
            "/plugin/demo/service",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"},
        )
        assert r_bg_cross.status_code == 403

        r_same_site_sub = client.get(
            "/plugin/demo/service",
            headers={"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "script"},
        )
        assert r_same_site_sub.status_code == 403

        r_iframe_cross = client.get(
            "/plugin/demo/service",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
        )
        assert r_iframe_cross.status_code == 403

        r_nav_cross = client.get(
            "/plugin/demo/service",
            headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"},
        )
        assert r_nav_cross.status_code == 200

        # Foreign Origin on POST rejected before hitting plugin.
        r_bad_post = client.post(
            "/plugin/demo/service/echo",
            content=b"no",
            headers={"Origin": "https://evil.example"},
        )
        assert r_bad_post.status_code == 403
        assert r_bad_post.headers.get("X-Error-Code") == "csrf_validation_failed"

        # Strict CSRF token mode uses /security/csrf-token csrf_token field.
        monkeypatch.setenv("NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN", "1")
        r_no_csrf = client.post(
            "/plugin/demo/service/echo",
            content=b"no-tok",
            headers={"Origin": origin},
        )
        assert r_no_csrf.status_code == 403
        assert r_no_csrf.headers.get("X-CSRF-Failure") == "token"
        r_tok = client.get("/security/csrf-token", headers={"Origin": origin})
        assert r_tok.status_code == 200
        csrf_token = r_tok.json()["csrf_token"]
        r_with_csrf = client.post(
            "/plugin/demo/service/echo",
            content=b"ok-tok",
            headers={"Origin": origin, "X-CSRF-Token": csrf_token},
        )
        assert r_with_csrf.status_code == 200
        assert r_with_csrf.content == b"ok-tok"
        monkeypatch.delenv("NEKO_PLUGIN_PAGE_MUTATION_REQUIRE_TOKEN", raising=False)

        # Denied permission returns 403 PLUGIN_PERMISSION_DENIED; master switch overrides it.
        perm["status"] = "denied"
        r_denied = client.get("/plugin/demo/service", headers={"Origin": origin})
        assert r_denied.status_code == 403
        assert r_denied.headers.get("X-Error-Code") == "PLUGIN_PERMISSION_DENIED"

        perm["checks_off"] = True
        r_master = client.get("/plugin/demo/service", headers={"Origin": origin})
        assert r_master.status_code == 200

        # Stopped / unregistered plugin returns 503.
        r_missing = client.get("/plugin/missing/service", headers={"Origin": origin})
        assert r_missing.status_code == 503
        assert r_missing.headers.get("X-Error-Code") == "PLUGIN_SERVICE_UNAVAILABLE"


def test_websocket_proxy_echo_cswsh_guard_and_opt_in_flag(
    live_service,
) -> None:
    app = _make_gateway_app()
    origin = "http://127.0.0.1:48916"
    host_header = "127.0.0.1:48916"
    port = live_service["port"]

    with TestClient(app, base_url=origin, client=("127.0.0.1", 50000)) as client:
        with client.websocket_connect(
            "/plugin/demo/service/ws/echo",
            headers={"Host": host_header, "Origin": origin},
            subprotocols=["neko-proto"],
        ) as ws:
            assert ws.accepted_subprotocol == "neko-proto"
            ws.send_text("ping")
            assert ws.receive_text() == "text:ping"
            ws.send_bytes(b"\x01\x02")
            assert ws.receive_bytes() == b"bin:\x01\x02"
            # Frames >1 MiB (within 16 MiB cap) succeed without Code 1009.
            big_payload = "x" * (1200 * 1024)
            ws.send_text(big_payload)
            assert ws.receive_text() == f"text:{big_payload}"

        # Foreign Origin (CSWSH) is rejected before accept with 4403.
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/plugin/demo/service/ws/echo",
                headers={"Host": host_header, "Origin": "https://evil.example"},
            ):
                pass

    # Re-issue grant with websocket_enabled=False -> WebSocket rejected 4403 while HTTP keeps working.
    tok2 = plugin_service_registry.issue("demo", lambda: True, websocket_enabled=False)
    live_service["token"] = tok2
    server2 = ManagedAsgiServer(
        _make_upstream_app(port_holder={"port": port}),
        plugin_id="demo",
        expected_token=tok2,
        root_path="/plugin/demo/service",
    )
    port2 = server2.start(timeout=5.0)
    plugin_service_registry.bind_port("demo", tok2, port2)
    try:
        with TestClient(app, base_url=origin, client=("127.0.0.1", 50000)) as client:
            assert client.get("/plugin/demo/service", headers={"Origin": origin}).status_code == 200
            with pytest.raises(Exception):
                with client.websocket_connect(
                    "/plugin/demo/service/ws/echo",
                    headers={"Host": host_header, "Origin": origin},
                ):
                    pass
    finally:
        plugin_service_registry.revoke(tok2)
        server2.stop()


def test_websocket_behind_proxy_origin_and_instance_identity(
    live_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await proxy_module.close_plugin_service_proxy()

    identity_box = {"identity": None}
    inner_app = FastAPI(lifespan=lifespan)
    inner_app.include_router(proxy_module.router)

    @inner_app.middleware("http")
    async def _noop_http(request: Request, call_next):
        return await call_next(request)

    class _InjectIdentityMiddleware:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        async def __call__(self, scope, receive, send):
            if identity_box["identity"] is not None:
                scope["neko.instance_identity"] = identity_box["identity"]
            return await self.wrapped(scope, receive, send)

    monkeypatch.setenv("NEKO_BEHIND_PROXY", "1")
    with TestClient(
        _InjectIdentityMiddleware(inner_app),
        base_url="https://neko.example",
        client=("127.0.0.1", 50000),
    ) as client:
        # TLS-terminated same-host HTTPS origin with Sec-Fetch-Site: same-origin is allowed.
        with client.websocket_connect(
            "/plugin/demo/service/ws/echo",
            headers={
                "Host": "neko.example",
                "Origin": "https://neko.example",
                "Sec-Fetch-Site": "same-origin",
            },
        ) as ws_ok:
            ws_ok.send_text("tls-ok")
            assert ws_ok.receive_text() == "text:tls-ok"

        # Foreign Origin is rejected.
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/plugin/demo/service/ws/echo",
                headers={
                    "Host": "neko.example",
                    "Origin": "https://evil.example",
                    "Sec-Fetch-Site": "cross-site",
                },
            ):
                pass

        # Non-browser WebSocket with X-Forwarded-For requires neko.instance_identity.
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/plugin/demo/service/ws/echo",
                headers={"Host": "neko.example", "X-Forwarded-For": "10.0.0.2"},
            ):
                pass

        identity_box["identity"] = "remote-session"
        with client.websocket_connect(
            "/plugin/demo/service/ws/echo",
            headers={"Host": "neko.example", "X-Forwarded-For": "10.0.0.2"},
        ) as ws_ident:
            ws_ident.send_text("ident-ok")
            assert ws_ident.receive_text() == "text:ident-ok"


def test_sse_streaming_through_middleware(live_service) -> None:
    app = _make_gateway_app(with_middleware=True)
    origin = "http://127.0.0.1:48916"

    with TestClient(app, base_url=origin, client=("127.0.0.1", 50000)) as client:
        r_sse = client.get(
            "/plugin/demo/service/events",
            headers={"Origin": origin, "Accept": "text/event-stream"},
        )
        assert r_sse.status_code == 200
        assert r_sse.headers.get("X-Accel-Buffering") == "no"
        assert "data: hello" in r_sse.text
        assert "data: bye" in r_sse.text

        # Pre-body upstream drop returns 502 and leaves zero dangling stream slots.
        import socket
        import threading

        drop_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        drop_sock.bind(("127.0.0.1", 0))
        drop_sock.listen(4)
        drop_port = int(drop_sock.getsockname()[1])

        def _accept_and_drop() -> None:
            try:
                conn, _addr = drop_sock.accept()
                try:
                    conn.recv(4096)
                finally:
                    conn.close()
            except OSError:
                pass

        drop_thread = threading.Thread(target=_accept_and_drop, daemon=True)
        drop_thread.start()
        assert plugin_service_registry.bind_port("demo", live_service["token"], drop_port)
        try:
            r_drop = client.get(
                "/plugin/demo/service/events",
                headers={"Origin": origin, "Accept": "text/event-stream"},
            )
            assert r_drop.status_code == 502
            grant = plugin_service_registry.resolve("demo")
            assert grant is not None and len(grant.active_streams) == 0
        finally:
            plugin_service_registry.bind_port("demo", live_service["token"], live_service["port"])
            drop_sock.close()
            drop_thread.join(timeout=1.0)


@pytest.mark.asyncio
async def test_sse_live_cancellation_midstream_error_and_master_switch(
    live_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket
    import threading
    import uvicorn
    from plugin.server.infrastructure.permission_switch import switch_store
    from plugin.server.routes import plugin_permission_switch

    app = _make_gateway_app(with_middleware=True)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    sock.setblocking(False)
    gw_port = int(sock.getsockname()[1])

    ready = threading.Event()

    class _GatewayServer(uvicorn.Server):
        def install_signal_handlers(self) -> None:
            return

        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            ready.set()

    server = _GatewayServer(
        uvicorn.Config(app, host="127.0.0.1", port=gw_port, log_config=None, access_log=False)
    )
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)

    try:
        async with httpx.AsyncClient(trust_env=False) as async_client:
            # 1. Permission deny cancels live SSE stream cleanly.
            async with async_client.stream(
                "GET",
                f"http://127.0.0.1:{gw_port}/plugin/demo/service/events?hold_open=1",
                headers={
                    "Origin": f"http://127.0.0.1:{gw_port}",
                    "Accept": "text/event-stream",
                },
            ) as resp:
                assert resp.status_code == 200
                lines = resp.aiter_lines()
                first = await asyncio.wait_for(lines.__anext__(), timeout=3.0)
                assert first == "data: hello"
                live_service["permission_state"]["status"] = "denied"
                proxy_module.notify_service_permission_change(frozenset({"demo"}))
                remaining = await asyncio.wait_for(
                    _collect_lines(lines),
                    timeout=3.0,
                )
                assert "data: bye" not in remaining

            # 2. Enabling enforcement via permission master switch cancels live denied SSE stream.
            switch_store.set_disabled(True)
            monkeypatch.setattr("plugin.core.capability_policy.checks_disabled", switch_store.disabled)
            try:
                async with async_client.stream(
                    "GET",
                    f"http://127.0.0.1:{gw_port}/plugin/demo/service/events?hold_open=1",
                    headers={
                        "Origin": f"http://127.0.0.1:{gw_port}",
                        "Accept": "text/event-stream",
                    },
                ) as resp2:
                    assert resp2.status_code == 200
                    lines2 = resp2.aiter_lines()
                    first2 = await asyncio.wait_for(lines2.__anext__(), timeout=3.0)
                    assert first2 == "data: hello"
                    plugin_permission_switch._write(False)
                    remaining2 = await asyncio.wait_for(_collect_lines(lines2), timeout=3.0)
                    assert "data: bye" not in remaining2
            finally:
                switch_store.set_disabled(False)
                live_service["permission_state"]["status"] = "granted"

            # 3. Mid-stream upstream error raises transport error AFTER status 200 and first-chunk (both HTTP and SSE).
            async with async_client.stream(
                "GET",
                f"http://127.0.0.1:{gw_port}/plugin/demo/service/broken-stream",
                headers={"Origin": f"http://127.0.0.1:{gw_port}"},
            ) as broken_resp:
                assert broken_resp.status_code == 200
                chunk_iter = broken_resp.aiter_bytes()
                first_chunk = await asyncio.wait_for(chunk_iter.__anext__(), timeout=3.0)
                assert first_chunk == b"first-chunk\n"
                with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError, httpx.StreamError)):
                    async for _chunk in chunk_iter:
                        pass

            async with async_client.stream(
                "GET",
                f"http://127.0.0.1:{gw_port}/plugin/demo/service/broken-sse",
                headers={
                    "Origin": f"http://127.0.0.1:{gw_port}",
                    "Accept": "text/event-stream",
                },
            ) as broken_sse_resp:
                assert broken_sse_resp.status_code == 200
                sse_lines = broken_sse_resp.aiter_lines()
                first_sse = await asyncio.wait_for(sse_lines.__anext__(), timeout=3.0)
                assert first_sse == "data: first-event"
                with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError, httpx.StreamError)):
                    async for _line in sse_lines:
                        pass

        grant = plugin_service_registry.resolve("demo")
        assert grant is not None and len(grant.active_streams) == 0
    finally:
        server.should_exit = True
        thread.join(timeout=2.0)
        sock.close()


async def _collect_lines(lines) -> list[str]:
    return [line async for line in lines]


@pytest.mark.asyncio
async def test_trailing_empty_segment_redirect_base_query_port_and_stalled_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Preserve trailing empty segment (`a//` -> `/a//`, distinct from `/a/`).
    assert proxy_module._build_upstream_path("a//", "/plugin/demo/service/a//") == "/a//"
    assert proxy_module._build_upstream_path("a/", "/plugin/demo/service/a/") == "/a/"
    assert proxy_module._build_upstream_path("", "/plugin/demo/service") == "/"

    # 2. Fragment-only redirect preserves original query; explicit query overrides it.
    assert (
        proxy_module._rewrite_location_header(
            "#summary",
            plugin_id="demo",
            upstream_port=18080,
            upstream_path="/report",
            upstream_query="view=print",
        )
        == "/plugin/demo/service/report?view=print#summary"
    )
    assert (
        proxy_module._rewrite_location_header(
            "?view=web#summary",
            plugin_id="demo",
            upstream_port=18080,
            upstream_path="/report",
            upstream_query="view=print",
        )
        == "/plugin/demo/service/report?view=web#summary"
    )

    # 3. _build_response_headers uses per-request upstream_port even if grant.port changes mid-flight.
    tok = plugin_service_registry.issue("port_race", lambda: True)
    try:
        plugin_service_registry.bind_port("port_race", tok, 18111)
        grant = plugin_service_registry.resolve("port_race")
        assert grant is not None
        fake_upstream = httpx.Response(
            302,
            headers={"Location": "http://127.0.0.1:18111/next?ok=1"},
        )
        plugin_service_registry.bind_port("port_race", tok, 18222)
        built = proxy_module._build_response_headers(
            fake_upstream,
            plugin_id="port_race",
            grant=grant,
            is_sse=False,
            method="GET",
            upstream_port=18111,
            upstream_path="/start",
        )
        assert dict((k.lower(), v) for k, v in built)["location"] == "/plugin/port_race/service/next?ok=1"
    finally:
        plugin_service_registry.revoke(tok)

    # 4. Stalled upload triggers _UPLOAD_CHUNK_IDLE_TIMEOUT and returns 504 cleanly.
    tok_stall = plugin_service_registry.issue("stall_demo", lambda: True)
    try:
        plugin_service_registry.bind_port("stall_demo", tok_stall, 18333)
        monkeypatch.setattr(proxy_module, "_UPLOAD_CHUNK_IDLE_TIMEOUT", 0.05)
        monkeypatch.setattr(proxy_module, "_is_listen_permission_denied", lambda _pid: False)

        class _FakeHeaders(dict):
            def getlist(self, key: str):
                return []

        class _FakeUrl:
            path = "/plugin/stall_demo/service/upload"
            query = ""
            scheme = "http"

        class _StalledRequest:
            method = "POST"
            headers = _FakeHeaders({"host": "127.0.0.1:48916", "transfer-encoding": "chunked"})
            url = _FakeUrl()
            scope = {"client": ("127.0.0.1", 50000)}

            async def stream(self):
                yield b"part-1"
                await asyncio.Event().wait()  # Never ends by itself: a stall must not let it finish before the limit.

        class _StallAwareClient:
            is_closed = False

            def build_request(self, *, method, url, headers, content, timeout):
                return {"method": method, "url": url, "headers": headers, "content": content, "timeout": timeout}

            async def send(self, req, stream=False):
                async for _chunk in req["content"]:
                    pass
                return httpx.Response(200)

        monkeypatch.setattr(
            plugin_service_registry,
            "get_http_client",
            lambda _grant: _StallAwareClient(),
        )
        with pytest.raises(HTTPException) as exc_info:
            await asyncio.wait_for(
                proxy_module._proxy_http_request(_StalledRequest(), "stall_demo", "upload"), 30  # type: ignore[arg-type]
            )
        assert exc_info.value.status_code == 504
        assert exc_info.value.headers["X-Error-Code"] == "PLUGIN_SERVICE_TIMEOUT"
    finally:
        plugin_service_registry.revoke(tok_stall)


def test_permission_read_fail_closed_immediate_revocation_and_remote_bare_read_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from plugin.server.application.plugins import permission_service

    monkeypatch.setattr("plugin.core.capability_policy.checks_disabled", lambda: False)
    permission_service.forget_remembered_permissions("cold_plug")
    permission_service.forget_remembered_permissions("warm_plug")

    state_by_plugin: dict[str, str | Exception] = {
        "cold_plug": RuntimeError("disk locked"),
        "warm_plug": RuntimeError("disk locked"),
    }

    def _mock_record(pid: str):
        val = state_by_plugin[pid]
        if isinstance(val, Exception):
            raise val
        return {"permissions": {LISTEN_PERMISSION: {"state": val}}}

    monkeypatch.setattr(permission_service, "permission_record", _mock_record)
    try:
        # 1. Store read failure ALWAYS fails closed on the enforcing proxy boundary,
        #    even when permission_service previously remembered a granted record.
        with permission_service._snapshot_lock:
            permission_service._remember(
                "warm_plug",
                1,
                {"permissions": {LISTEN_PERMISSION: {"state": "granted"}}},
            )
        assert proxy_module._is_listen_permission_denied("cold_plug") is True
        assert proxy_module._is_listen_permission_denied("warm_plug") is True

        # 2. Immediately after a read failure (zero backoff window), revoking
        #    system.network:listen cancels active streams on the spot.
        tok = plugin_service_registry.issue("warm_plug", lambda: True)
        cancelled: list[str] = []
        monkeypatch.setattr(
            plugin_service_registry,
            "cancel_active_streams",
            lambda pid: cancelled.append(pid),
        )
        try:
            state_by_plugin["warm_plug"] = "granted"
            assert proxy_module._is_listen_permission_denied("warm_plug") is False
            # Trigger a transient failure on another plugin, then immediately revoke warm_plug.
            assert proxy_module._is_listen_permission_denied("cold_plug") is True
            state_by_plugin["warm_plug"] = "denied"
            proxy_module._apply_permission_change_sync(frozenset({"warm_plug"}))
            assert cancelled == ["warm_plug"]
        finally:
            plugin_service_registry.revoke(tok)
    finally:
        permission_service.forget_remembered_permissions("cold_plug")
        permission_service.forget_remembered_permissions("warm_plug")

    # Remote non-local read without Origin/Sec-Fetch-Site/Referer/instance_identity is rejected (403).
    remote_req = SimpleNamespace(
        headers={},
        scope={"client": ("203.0.113.10", 54321)},
        client=SimpleNamespace(host="203.0.113.10", port=54321),
    )
    with pytest.raises(HTTPException) as exc_info:
        proxy_module._require_service_read_access(remote_req)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 403
    assert exc_info.value.headers["X-Error-Code"] == "origin_not_allowed"


def test_rewrite_location_header_supports_https_protocol_relative_and_sibling_namespace() -> None:
    assert (
        proxy_module._rewrite_location_header(
            "https://127.0.0.1:5005/next?step=2#done",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "/plugin/demo/service/next?step=2#done"
    )
    assert (
        proxy_module._rewrite_location_header(
            "//127.0.0.1:5005/login?from=proto_rel",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "/plugin/demo/service/login?from=proto_rel"
    )
    assert (
        proxy_module._rewrite_location_header(
            "//cdn.example.com/assets/app.js",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "//cdn.example.com/assets/app.js"
    )
    assert (
        proxy_module._rewrite_location_header(
            "/plugin/demo/ui/done.html?ok=1",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "/plugin/demo/ui/done.html?ok=1"
    )
    # Host management subpaths (/stop, /reload, /config) must NOT be exempted as public UI surfaces.
    assert (
        proxy_module._rewrite_location_header(
            "/plugin/demo/stop",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "/plugin/demo/service/plugin/demo/stop"
    )
    assert (
        proxy_module._rewrite_location_header(
            "https://localhost/login",
            plugin_id="demo",
            upstream_port=443,
        )
        == "/plugin/demo/service/login"
    )
    # Default HTTPS port (443) must not match a non-443 upstream HTTP/HTTPS port, and vice versa.
    assert (
        proxy_module._rewrite_location_header(
            "https://127.0.0.1/login",
            plugin_id="demo",
            upstream_port=80,
        )
        == "https://127.0.0.1/login"
    )
    assert (
        proxy_module._rewrite_location_header(
            "https://testserver/plugin/demo/service/range",
            plugin_id="demo",
            upstream_port=5005,
        )
        == "https://testserver/plugin/demo/service/range"
    )
