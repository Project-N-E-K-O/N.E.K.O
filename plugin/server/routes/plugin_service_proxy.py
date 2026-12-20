"""Host reverse proxy routes for plugin-local HTTP/SSE/WebSocket services.

Maps ``/plugin/{plugin_id}/service`` and ``/plugin/{plugin_id}/service/{path:path}``
to a plugin's loopback endpoint registered in :data:`plugin_service_registry`,
preserving HTTP/1.1 streaming (including ``Range``/``206`` and ``ETag``/``304``),
SSE with immediate client-disconnect cancellation, and bidirectional WebSockets.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from starlette.requests import ClientDisconnect
from utils.host_origin_guard import _canonicalize_hostname

if TYPE_CHECKING:
    import httpx2 as httpx

from plugin.core.service_proxy_registry import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_POOL_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    DEFAULT_WRITE_TIMEOUT,
    LISTEN_PERMISSION,
    SERVICE_TOKEN_HEADER,
    ServiceGrant,
    plugin_service_registry,
)
from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions.catalog import PLUGIN_PERMISSION_DENIED
from plugin.server.infrastructure.mutation_auth import (
    PluginPageMutationGuardedRoute,
    _configured_origins,
    _explicit_origins,
    _is_loopback,
    _local_request,
    _normalize_origin,
    _origin_from_referer,
    _trusted_origin,
)

logger = get_logger("server.routes.plugin_service_proxy")

router = APIRouter(tags=["plugin-service-proxy"])
mutation_router = APIRouter(
    tags=["plugin-service-proxy"],
    route_class=PluginPageMutationGuardedRoute,
)

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
})
_REQUEST_STRIP_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    "host",
    "accept-encoding",
    "cookie",
    "authorization",
    "x-csrf-token",
    "forwarded",
    "x-real-ip",
    "x-neko-plugin-token",
    "x-neko-internal-service",
    "x-neko-market-internal",
    "x-neko-market-public-origin",
})
_RESPONSE_STRIP_HEADERS = _HOP_BY_HOP_HEADERS | frozenset({
    "set-cookie",
    "date",
    "server",
    "x-csrf-failure",
})
_WS_HANDSHAKE_STRIP_HEADERS = _REQUEST_STRIP_HEADERS | frozenset({
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-accept",
    "sec-websocket-protocol",
})
_LOCALHOST_HOSTS = frozenset({"127.0.0.1", "localhost"})
_SSE_DISCONNECT_POLL_SECONDS = 0.25
_UPLOAD_CHUNK_IDLE_TIMEOUT = DEFAULT_WRITE_TIMEOUT
_WS_MAX_MESSAGE_BYTES = 16 * 1024 * 1024
_WS_CLOSE_TIMEOUT_SECONDS = 2.0
_WS_CANCEL_CLOSE_TIMEOUT_SECONDS = 1.5

_PERMISSION_LISTENER_INSTALLED = False
_LISTENER_LOCK = threading.Lock()
_PENDING_PERMISSION_CHECK_ALL = False
_PENDING_PERMISSION_PLUGINS: set[str] = set()
_PERMISSION_WORKER_RUNNING = False


def _service_prefix(plugin_id: str) -> str:
    return f"/plugin/{quote(plugin_id, safe='')}/service"


def _is_listen_permission_denied(plugin_id: str) -> bool:
    """Enforce ``system.network:listen`` fail-closed on the reverse-proxy boundary.

    Design decision: unlike ``capability_gate`` (which is observe-only audit with
    ``REFUSES_CALLS = False`` on the synchronous RPC event loop and therefore
    backs off to ``_last_records`` for 5s on store read errors), this proxy is an
    *enforcing* security boundary and runs off the event loop via
    ``asyncio.to_thread`` / ``plugin-service-perm-sync``. We intentionally keep
    this check stateless and fail-closed:
      1. Store read failures return ``True`` (403 / stream teardown) rather than
         serving from stale cached grants.
      2. Permission-change notifications always read fresh store state immediately,
         so revoking ``system.network:listen`` cancels active SSE/WebSocket streams
         without any backoff stale-cache window.
    """
    from plugin.core.capability_policy import checks_disabled
    from plugin.server.application.plugins.permission_service import resolved_states

    if checks_disabled():
        return False
    _, states, read_failed = resolved_states(plugin_id)
    if read_failed:
        return True
    state = states.get(LISTEN_PERMISSION)
    return getattr(state, "status", None) == "denied"


def _apply_permission_change_sync(plugin_ids: frozenset[str] | None) -> None:
    from plugin.core.capability_policy import checks_disabled

    if checks_disabled():
        return
    active = set(plugin_service_registry.active_plugin_ids())
    if not active:
        return
    targets = tuple(active) if plugin_ids is None else tuple(pid for pid in plugin_ids if pid in active)
    for plugin_id in targets:
        try:
            if _is_listen_permission_denied(plugin_id):
                plugin_service_registry.cancel_active_streams(plugin_id)
        except Exception:
            logger.debug(
                "Failed checking '{}' permission change for plugin {}",
                LISTEN_PERMISSION,
                plugin_id,
            )


def _drain_permission_change_queue() -> None:
    global _PENDING_PERMISSION_CHECK_ALL, _PERMISSION_WORKER_RUNNING
    while True:
        with _LISTENER_LOCK:
            check_all = _PENDING_PERMISSION_CHECK_ALL
            batch = frozenset(_PENDING_PERMISSION_PLUGINS)
            _PENDING_PERMISSION_CHECK_ALL = False
            _PENDING_PERMISSION_PLUGINS.clear()
            if not check_all and not batch:
                _PERMISSION_WORKER_RUNNING = False
                return
        _apply_permission_change_sync(None if check_all else batch)


def notify_service_permission_change(plugin_ids: frozenset[str] | None) -> None:
    """Schedule stream cancellation checks off any store-lock call stack."""
    global _PENDING_PERMISSION_CHECK_ALL, _PERMISSION_WORKER_RUNNING
    with _LISTENER_LOCK:
        if plugin_ids is None:
            _PENDING_PERMISSION_CHECK_ALL = True
            _PENDING_PERMISSION_PLUGINS.clear()
        elif not _PENDING_PERMISSION_CHECK_ALL:
            _PENDING_PERMISSION_PLUGINS.update(plugin_ids)
        if _PERMISSION_WORKER_RUNNING:
            return
        _PERMISSION_WORKER_RUNNING = True
    thread = threading.Thread(
        target=_drain_permission_change_queue,
        name="plugin-service-perm-sync",
        daemon=True,
    )
    thread.start()


def install_service_permission_listener() -> None:
    """Subscribe to permission store updates so revoked listen grants cancel live streams."""
    global _PERMISSION_LISTENER_INSTALLED
    if _PERMISSION_LISTENER_INSTALLED:
        return
    from plugin.server.infrastructure.plugin_permissions import add_change_listener

    add_change_listener(notify_service_permission_change)
    _PERMISSION_LISTENER_INSTALLED = True


def _deny_http_permission(plugin_id: str) -> None:
    raise HTTPException(
        status_code=403,
        detail={
            "error_code": PLUGIN_PERMISSION_DENIED,
            "permission": LISTEN_PERMISSION,
            "detail": f"Plugin '{plugin_id}' is denied permission '{LISTEN_PERMISSION}'",
        },
        headers={"X-Error-Code": PLUGIN_PERMISSION_DENIED},
    )


def _require_service_read_access(request: Request) -> None:
    sec_fetch_mode = (request.headers.get("sec-fetch-mode") or "").strip().lower()
    sec_fetch_dest = (request.headers.get("sec-fetch-dest") or "").strip().lower()
    if sec_fetch_mode == "navigate" and sec_fetch_dest == "document":
        return

    origin_header = request.headers.get("origin")
    if origin_header is not None:
        origin = _normalize_origin(origin_header)
        if not _trusted_origin(request, origin):
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "origin_not_allowed",
                    "detail": "Cross-origin read is not allowed",
                },
                headers={"X-Error-Code": "origin_not_allowed"},
            )
        return

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site in {"same-origin", "none"}:
        return
    if sec_fetch_site == "cross-site":
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "cross_site_blocked",
                "detail": "Cross-site background request is not allowed",
            },
            headers={"X-Error-Code": "cross_site_blocked"},
        )
    if sec_fetch_site == "same-site":
        ref_origin = _origin_from_referer(request.headers.get("referer"))
        if not ref_origin or not _trusted_origin(request, ref_origin):
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "origin_not_allowed",
                    "detail": "Untrusted same-site subresource request is not allowed",
                },
                headers={"X-Error-Code": "origin_not_allowed"},
            )
        return
    if sec_fetch_site:
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "origin_not_allowed",
                "detail": "Untrusted Sec-Fetch-Site request is not allowed",
            },
            headers={"X-Error-Code": "origin_not_allowed"},
        )

    referer = request.headers.get("referer")
    if referer is not None:
        ref_origin = _origin_from_referer(referer)
        if not ref_origin or not _trusted_origin(request, ref_origin):
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "origin_not_allowed",
                    "detail": "Untrusted referer read is not allowed",
                },
                headers={"X-Error-Code": "origin_not_allowed"},
            )
        return

    if _local_request(request) or request.scope.get("neko.instance_identity"):
        return
    raise HTTPException(
        status_code=403,
        detail={
            "error_code": "origin_not_allowed",
            "detail": "Untrusted remote read without origin metadata is not allowed",
        },
        headers={"X-Error-Code": "origin_not_allowed"},
    )


def _has_ws_browser_metadata(websocket: WebSocket) -> bool:
    return any(
        websocket.headers.get(name)
        for name in ("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest", "sec-fetch-user")
    )


def _websocket_host_info(websocket: WebSocket) -> tuple[str, int | None]:
    raw_host = str(websocket.headers.get("host") or "").strip()
    if not raw_host:
        return "", None
    try:
        parsed = urlsplit(f"http://{raw_host}")
        canonical = _canonicalize_hostname(parsed.hostname)
        host = canonical[0] if canonical is not None else (parsed.hostname or "")
        return host, parsed.port
    except ValueError:
        return "", None


def _websocket_origin_allowed(websocket: WebSocket) -> bool:
    origin_header = websocket.headers.get("origin")
    if origin_header is not None:
        origin = _normalize_origin(origin_header)
        if not origin:
            return False
        ws_scheme = (websocket.url.scheme or "").lower()
        http_scheme = "https" if ws_scheme in {"https", "wss"} else "http"
        host_header = websocket.headers.get("host", "")
        target = _normalize_origin(f"{http_scheme}://{host_header}")
        target_host, _ = _websocket_host_info(websocket)
        host_is_loopback = _is_loopback(target_host or websocket.url.hostname)
        behind_proxy = os.environ.get("NEKO_BEHIND_PROXY", "").strip() == "1"
        parsed_origin = urlsplit(origin)

        if origin == target or origin in _explicit_origins():
            return True
        if host_is_loopback and origin in _configured_origins():
            return True
        if (
            behind_proxy
            and host_is_loopback
            and parsed_origin.scheme == "https"
            and target_host
            and parsed_origin.hostname == target_host
        ):
            return True
        # Intentional NAS/LAN compatibility contract (matches
        # `mutation_auth.py:_authorize_mutation` and `local-mutation-auth.md`):
        # browsers omit `Sec-Fetch-Site` on plain-HTTP LAN origins, where an outer
        # reverse proxy mapping ports relies on this non-loopback hostname fallback.
        # Only reject when the browser explicitly marks `same-site` / `cross-site`
        # (HTTPS cross-port); missing `Sec-Fetch-Site` stays allowed on purpose.
        if (
            target
            and not host_is_loopback
            and parsed_origin.hostname == urlsplit(target).hostname
            and websocket.headers.get("sec-fetch-site", "same-origin") == "same-origin"
        ):
            return True
        return False

    if websocket.headers.get("referer") or _has_ws_browser_metadata(websocket):
        return False
    return bool(
        _local_request(websocket)  # type: ignore[arg-type]
        or websocket.scope.get("neko.instance_identity")
    )


def _build_upstream_path(raw_path: str, request_path: str) -> str | None:
    """Validate and encode a relative subpath, preserving all empty segments and trailing slash."""
    if not raw_path or raw_path == "/":
        return "/"
    rel = raw_path[1:] if raw_path.startswith("/") else raw_path
    if request_path.endswith("/") and not rel.endswith("/"):
        rel += "/"
    segments = rel.split("/")
    if any(
        seg in (".", "..")
        or "\\" in seg
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in seg)
        for seg in segments
    ):
        return None
    return "/" + "/".join(quote(seg, safe="-._~!$&'()*+,;=:@") for seg in segments)


def _connection_header_tokens(headers: Mapping[str, str] | Any) -> set[str]:
    tokens: set[str] = set()
    if hasattr(headers, "getlist"):
        values = headers.getlist("connection")
    elif hasattr(headers, "get_list"):
        values = headers.get_list("connection", split_commas=False)
    else:
        raw = headers.get("connection") if isinstance(headers, Mapping) else None
        values = [raw] if raw else []
    for raw_value in values:
        for item in str(raw_value).split(","):
            name = item.strip().lower()
            if name:
                tokens.add(name)
    return tokens


def _filter_request_headers(
    request_headers: Any,
    *,
    plugin_id: str,
    grant: ServiceGrant,
    scheme: str,
    strip_set: frozenset[str] = _REQUEST_STRIP_HEADERS,
    force_identity_encoding: bool = True,
) -> list[tuple[str, str]]:
    dynamic_hop = _connection_header_tokens(request_headers)
    forwarded_headers: list[tuple[str, str]] = []
    for raw_name, raw_value in request_headers.items():
        lowered = str(raw_name).lower()
        if lowered in strip_set or lowered in dynamic_hop or lowered.startswith("x-forwarded-"):
            continue
        forwarded_headers.append((str(raw_name), str(raw_value)))

    host_header = str(request_headers.get("host") or "").strip()
    forwarded_headers.append((SERVICE_TOKEN_HEADER, grant.token))
    forwarded_headers.append(("X-Forwarded-Prefix", _service_prefix(plugin_id)))
    forwarded_headers.append(("X-Forwarded-Proto", scheme))
    if host_header:
        forwarded_headers.append(("X-Forwarded-Host", host_header))
    if force_identity_encoding:
        forwarded_headers.append(("Accept-Encoding", "identity"))
    return forwarded_headers


def _is_plugin_public_surface_path(target_path: str, plugin_id: str) -> bool:
    """Return True only for `/plugin/{id}/service` or `/plugin/{id}/ui` subtrees (never lifecycle routes like `/stop`)."""
    escaped = quote(plugin_id, safe="")
    for sub in ("service", "ui"):
        base = f"/plugin/{escaped}/{sub}"
        if target_path == base or target_path.startswith(base + "/"):
            return True
    return False


def _rewrite_location_header(
    value: str,
    *,
    plugin_id: str,
    upstream_port: int,
    upstream_path: str = "/",
    upstream_query: str = "",
) -> str:
    # Design decision: support both `@service.asgi()` apps (which already know
    # their public authority + root_path) and prefix-unaware `bind_port()` apps:
    # - Rewrite internal loopback URLs (http/https/protocol-relative `//`) matching
    #   `upstream_port` into `/plugin/{id}/service/...`.
    # - Rewrite relative / root-relative redirects into `/plugin/{id}/service/...`,
    #   while exempting paths already targeting `/plugin/{id}/service` or sibling
    #   `/plugin/{id}/ui` surfaces (excluding host management routes like `/stop`).
    # - Pass external origin redirects (e.g. OAuth providers) and public-host
    #   redirects generated by ASGI `root_path` through untouched.
    raw = value.strip()
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme.lower()
        default_port = 443 if scheme == "https" else 80
        port = parsed.port if parsed.port is not None else default_port
    except ValueError:
        return value
    prefix = _service_prefix(plugin_id)
    if not parsed.scheme and not parsed.netloc:
        from urllib.parse import urljoin

        base_path = upstream_path if upstream_path.startswith("/") else f"/{upstream_path}"
        base_url = f"http://127.0.0.1:{upstream_port}{base_path}"
        if upstream_query:
            base_url += f"?{upstream_query}"
        resolved = urlsplit(urljoin(base_url, raw))
        target_path = resolved.path or "/"
        if _is_plugin_public_surface_path(target_path, plugin_id):
            rewritten = target_path
        else:
            rewritten = f"{prefix}{target_path}"
        if resolved.query:
            rewritten += f"?{resolved.query}"
        if resolved.fragment:
            rewritten += f"#{resolved.fragment}"
        return rewritten
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https", ""} or host not in _LOCALHOST_HOSTS:
        return value
    if port != upstream_port:
        return value

    target_path = parsed.path if parsed.path.startswith("/") else f"/{parsed.path}" if parsed.path else "/"
    if _is_plugin_public_surface_path(target_path, plugin_id):
        rewritten = target_path
    else:
        rewritten = f"{prefix}{target_path}"
    if parsed.query:
        rewritten += f"?{parsed.query}"
    if parsed.fragment:
        rewritten += f"#{parsed.fragment}"
    return rewritten


def _has_csp_frame_ancestors(headers: httpx.Headers) -> bool:
    for raw_name, raw_value in headers.multi_items():
        if raw_name.lower() == "content-security-policy" and "frame-ancestors" in raw_value.lower():
            return True
    return False


def _build_response_headers(
    upstream: httpx.Response,
    *,
    plugin_id: str,
    grant: ServiceGrant,
    is_sse: bool,
    method: str,
    upstream_port: int | None = None,
    upstream_path: str = "/",
    upstream_query: str = "",
) -> list[tuple[str, str]]:
    dynamic_hop = _connection_header_tokens(upstream.headers)
    is_redirect = 300 <= upstream.status_code < 400
    strip_content_length = is_sse or upstream.status_code < 200 or upstream.status_code == 204
    target_port = upstream_port if upstream_port is not None else grant.port
    headers: list[tuple[str, str]] = []
    has_xcto = False
    has_xfo = False
    has_accel_buffering = False

    for raw_name, raw_value in upstream.headers.multi_items():
        lowered = raw_name.lower()
        if lowered in _RESPONSE_STRIP_HEADERS or lowered in dynamic_hop:
            continue
        if strip_content_length and lowered == "content-length":
            continue
        value = raw_value
        if is_redirect and lowered == "location" and target_port is not None:
            value = _rewrite_location_header(
                value,
                plugin_id=plugin_id,
                upstream_port=target_port,
                upstream_path=upstream_path,
                upstream_query=upstream_query,
            )
        if lowered == "x-content-type-options":
            has_xcto = True
        elif lowered == "x-frame-options":
            has_xfo = True
        elif lowered == "x-accel-buffering":
            has_accel_buffering = True
        headers.append((raw_name, value))

    if not has_xcto:
        headers.append(("X-Content-Type-Options", "nosniff"))
    if not has_xfo and not _has_csp_frame_ancestors(upstream.headers):
        headers.append(("X-Frame-Options", "SAMEORIGIN"))
    if is_sse and method != "HEAD" and not has_accel_buffering:
        headers.append(("X-Accel-Buffering", "no"))
    return headers


def _apply_header_pairs(response: Response, header_pairs: list[tuple[str, str]], *, is_head: bool = False) -> Response:
    if (is_head or any(name.lower() == "content-length" for name, _ in header_pairs)) and "content-length" in response.headers:
        del response.headers["content-length"]
    for name, value in header_pairs:
        response.headers.append(name, value)
    return response


class _ManagedProxyStreamingResponse(StreamingResponse):
    """StreamingResponse guaranteeing upstream/slot teardown even if pre-body send fails."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        *,
        status_code: int,
        cleanup: Any,
    ) -> None:
        super().__init__(content, status_code=status_code)
        self._proxy_cleanup = cleanup

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._proxy_cleanup()


async def _proxy_http_request(request: Request, plugin_id: str, path: str) -> Response:
    import httpx2 as httpx

    method = request.method.upper()
    if method in {"GET", "HEAD", "OPTIONS"}:
        _require_service_read_access(request)

    if await asyncio.to_thread(_is_listen_permission_denied, plugin_id):
        _deny_http_permission(plugin_id)

    grant = plugin_service_registry.resolve(plugin_id)
    if grant is None or grant.port is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "PLUGIN_SERVICE_UNAVAILABLE",
                "detail": f"Plugin '{plugin_id}' service is not running",
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_UNAVAILABLE"},
        )
    upstream_port = grant.port

    upstream_path = _build_upstream_path(path, request.url.path)
    if upstream_path is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "INVALID_SERVICE_PATH",
                "detail": "Invalid plugin service path",
            },
            headers={"X-Error-Code": "INVALID_SERVICE_PATH"},
        )

    query_suffix = f"?{request.url.query}" if request.url.query else ""
    upstream_url = f"http://127.0.0.1:{upstream_port}{upstream_path}{query_suffix}"
    forwarded_headers = _filter_request_headers(
        request.headers,
        plugin_id=plugin_id,
        grant=grant,
        scheme=request.url.scheme or "http",
    )

    has_body = method not in {"GET", "HEAD", "OPTIONS"} or (
        "content-length" in request.headers or "transfer-encoding" in request.headers
    )
    upload_done = asyncio.Event()

    async def _tracked_upload_stream() -> AsyncIterator[bytes]:
        stream_iter = request.stream()
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        stream_iter.__anext__(),
                        timeout=_UPLOAD_CHUNK_IDLE_TIMEOUT,
                    )
                except StopAsyncIteration:
                    break
                yield chunk
        finally:
            upload_done.set()
            aclose = getattr(stream_iter, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(BaseException):
                    await aclose()

    try:
        client = plugin_service_registry.get_http_client(grant)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "PLUGIN_SERVICE_UNAVAILABLE",
                "detail": str(exc),
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_UNAVAILABLE"},
        ) from exc

    req = client.build_request(
        method=method,
        url=upstream_url,
        headers=forwarded_headers,
        content=_tracked_upload_stream() if has_body else None,
        timeout=httpx.Timeout(
            connect=DEFAULT_CONNECT_TIMEOUT,
            read=None,
            write=DEFAULT_WRITE_TIMEOUT,
            pool=DEFAULT_POOL_TIMEOUT,
        ),
    )

    async def _send_upstream_request() -> httpx.Response:
        if not has_body:
            return await asyncio.wait_for(client.send(req, stream=True), timeout=DEFAULT_READ_TIMEOUT)
        send_task = asyncio.create_task(client.send(req, stream=True))
        upload_wait = asyncio.create_task(upload_done.wait())
        try:
            while not send_task.done() and not upload_done.is_set():
                await asyncio.wait({send_task, upload_wait}, return_when=asyncio.FIRST_COMPLETED)
            if not send_task.done():
                return await asyncio.wait_for(asyncio.shield(send_task), timeout=DEFAULT_READ_TIMEOUT)
            return await send_task
        except BaseException:
            if not send_task.done():
                send_task.cancel()
                with contextlib.suppress(BaseException):
                    await send_task
            raise
        finally:
            if not upload_wait.done():
                upload_wait.cancel()
                with contextlib.suppress(BaseException):
                    await upload_wait

    try:
        upstream = await _send_upstream_request()
    except ClientDisconnect:
        return Response(status_code=499)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "PLUGIN_SERVICE_BAD_GATEWAY",
                "detail": f"Plugin '{plugin_id}' service connection failed",
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_BAD_GATEWAY"},
        ) from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise HTTPException(
            status_code=504,
            detail={
                "error_code": "PLUGIN_SERVICE_TIMEOUT",
                "detail": f"Plugin '{plugin_id}' service request timed out",
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_TIMEOUT"},
        ) from exc
    except RuntimeError as exc:
        if client.is_closed:
            raise HTTPException(
                status_code=503,
                detail={
                    "error_code": "PLUGIN_SERVICE_UNAVAILABLE",
                    "detail": f"Plugin '{plugin_id}' service stopped",
                },
                headers={"X-Error-Code": "PLUGIN_SERVICE_UNAVAILABLE"},
            ) from exc
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "PLUGIN_SERVICE_BAD_GATEWAY",
                "detail": f"Plugin '{plugin_id}' service gateway error",
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_BAD_GATEWAY"},
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error_code": "PLUGIN_SERVICE_BAD_GATEWAY",
                "detail": f"Plugin '{plugin_id}' service gateway error",
            },
            headers={"X-Error-Code": "PLUGIN_SERVICE_BAD_GATEWAY"},
        ) from exc

    response_handed_off = False
    try:
        upstream_ct = (upstream.headers.get("content-type") or "").lower()
        is_sse = upstream.status_code == 200 and "text/event-stream" in upstream_ct
        response_headers = _build_response_headers(
            upstream,
            plugin_id=plugin_id,
            grant=grant,
            is_sse=is_sse and method != "HEAD",
            method=method,
            upstream_port=upstream_port,
            upstream_path=upstream_path,
            upstream_query=request.url.query,
        )

        if method == "HEAD" or upstream.status_code == 204 or upstream.status_code == 304:
            status_code = upstream.status_code
            await upstream.aclose()
            response_handed_off = True
            resp = Response(status_code=status_code)
            return _apply_header_pairs(resp, response_headers, is_head=(method == "HEAD"))

        if is_sse:
            cancel_event = asyncio.Event()
            slot_task = asyncio.create_task(
                cancel_event.wait(),
                name=f"plugin-sse-slot-{plugin_id}",
            )
            slot_status = plugin_service_registry.acquire_stream_slot_status(grant, slot_task)
            if slot_status != "ok":
                cancel_event.set()
                slot_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await slot_task
                if slot_status == "inactive":
                    raise HTTPException(
                        status_code=503,
                        detail={
                            "error_code": "PLUGIN_SERVICE_UNAVAILABLE",
                            "detail": f"Plugin '{plugin_id}' local service is not available",
                        },
                        headers={"X-Error-Code": "PLUGIN_SERVICE_UNAVAILABLE"},
                    )
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error_code": "PLUGIN_SERVICE_STREAM_LIMIT",
                        "detail": f"Plugin '{plugin_id}' active stream limit reached",
                    },
                    headers={"X-Error-Code": "PLUGIN_SERVICE_STREAM_LIMIT"},
                )

            cleaned_up = False

            async def _cleanup_sse() -> None:
                nonlocal cleaned_up
                if cleaned_up:
                    return
                cleaned_up = True
                cancel_event.set()
                if not slot_task.done():
                    slot_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await slot_task
                with contextlib.suppress(Exception):
                    await upstream.aclose()
                plugin_service_registry.release_stream_slot(grant, slot_task)

            try:
                if await asyncio.to_thread(_is_listen_permission_denied, plugin_id):
                    await _cleanup_sse()
                    response_handed_off = True
                    _deny_http_permission(plugin_id)

                async def _sse_body() -> AsyncIterator[bytes]:
                    iterator = upstream.aiter_raw()
                    while not slot_task.done():
                        if await request.is_disconnected():
                            break
                        next_task = asyncio.create_task(iterator.__anext__())
                        try:
                            while not next_task.done():
                                done, _ = await asyncio.wait(
                                    {next_task, slot_task},
                                    timeout=_SSE_DISCONNECT_POLL_SECONDS,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if slot_task in done or await request.is_disconnected():
                                    return
                                if next_task in done:
                                    break
                            chunk = await next_task
                        except StopAsyncIteration:
                            break
                        finally:
                            if not next_task.done():
                                next_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, httpx.HTTPError, Exception):
                                await next_task
                        if chunk:
                            yield chunk

                resp = _ManagedProxyStreamingResponse(
                    _sse_body(),
                    status_code=upstream.status_code,
                    cleanup=_cleanup_sse,
                )
                _apply_header_pairs(resp, response_headers)
                response_handed_off = True
                return resp
            except BaseException:
                await _cleanup_sse()
                response_handed_off = True
                raise

        cleaned_http = False

        async def _cleanup_http() -> None:
            nonlocal cleaned_http
            if cleaned_http:
                return
            cleaned_http = True
            with contextlib.suppress(Exception):
                await upstream.aclose()

        async def _http_body() -> AsyncIterator[bytes]:
            iterator = upstream.aiter_raw()
            while True:
                try:
                    chunk = await asyncio.wait_for(iterator.__anext__(), timeout=DEFAULT_READ_TIMEOUT)
                except StopAsyncIteration:
                    break
                if chunk:
                    yield chunk

        resp = _ManagedProxyStreamingResponse(
            _http_body(),
            status_code=upstream.status_code,
            cleanup=_cleanup_http,
        )
        try:
            _apply_header_pairs(resp, response_headers)
        except BaseException:
            await _cleanup_http()
            response_handed_off = True
            raise
        response_handed_off = True
        return resp
    finally:
        if not response_handed_off:
            with contextlib.suppress(Exception):
                await upstream.aclose()


def _clamp_ws_close_code(code: int | None) -> int:
    if code is None:
        return 1000
    if 1000 <= code <= 1003 or 1007 <= code <= 1014 or 3000 <= code <= 4999:
        return code
    return 1000


def _clamp_ws_close_reason(reason: str | None) -> str:
    if not reason:
        return ""
    raw = str(reason).encode("utf-8", errors="ignore")
    if len(raw) <= 123:
        return raw.decode("utf-8", errors="ignore")
    return raw[:123].decode("utf-8", errors="ignore")


@router.api_route("/plugin/{plugin_id}/service", methods=["GET", "HEAD", "OPTIONS"])
async def proxy_plugin_service_root_read(request: Request, plugin_id: str) -> Response:
    if request.method.upper() in {"GET", "HEAD"}:
        _require_service_read_access(request)
        query_suffix = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(
            url=f"{_service_prefix(plugin_id)}/{query_suffix}",
            status_code=307,
        )
    return await _proxy_http_request(request, plugin_id, "")


@router.api_route("/plugin/{plugin_id}/service/{path:path}", methods=["GET", "HEAD", "OPTIONS"])
async def proxy_plugin_service_path_read(request: Request, plugin_id: str, path: str) -> Response:
    return await _proxy_http_request(request, plugin_id, path)


@mutation_router.api_route(
    "/plugin/{plugin_id}/service",
    methods=["POST", "PUT", "PATCH", "DELETE"],
)
async def proxy_plugin_service_root_mutation(request: Request, plugin_id: str) -> Response:
    return await _proxy_http_request(request, plugin_id, "")


@mutation_router.api_route(
    "/plugin/{plugin_id}/service/{path:path}",
    methods=["POST", "PUT", "PATCH", "DELETE"],
)
async def proxy_plugin_service_path_mutation(
    request: Request,
    plugin_id: str,
    path: str,
) -> Response:
    return await _proxy_http_request(request, plugin_id, path)


async def _proxy_websocket(websocket: WebSocket, plugin_id: str, path: str) -> None:
    if not _websocket_origin_allowed(websocket):
        await websocket.close(code=4403, reason="Forbidden")
        return

    if await asyncio.to_thread(_is_listen_permission_denied, plugin_id):
        await websocket.close(code=4403, reason="Permission denied")
        return

    grant = plugin_service_registry.resolve(plugin_id)
    if grant is None or grant.port is None:
        await websocket.close(code=4503, reason="Plugin service unavailable")
        return

    if not grant.websocket_enabled:
        await websocket.close(code=4403, reason="WebSocket not enabled")
        return

    upstream_path = _build_upstream_path(path, websocket.url.path)
    if upstream_path is None:
        await websocket.close(code=4400, reason="Invalid path")
        return

    import websockets.asyncio.client as ws_client
    import websockets.exceptions as ws_exc

    current_task = asyncio.current_task()
    if current_task is None:
        await websocket.close(code=4503, reason="Plugin service unavailable")
        return
    slot_status = plugin_service_registry.acquire_stream_slot_status(grant, current_task)
    if slot_status != "ok":
        reason = "Plugin service unavailable" if slot_status == "inactive" else "Stream limit exceeded"
        await websocket.close(code=4503, reason=reason)
        return

    upstream_ws = None
    accepted = False
    try:
        if await asyncio.to_thread(_is_listen_permission_denied, plugin_id):
            await websocket.close(code=4403, reason="Permission denied")
            return

        query_suffix = f"?{websocket.url.query}" if websocket.url.query else ""
        upstream_url = f"ws://127.0.0.1:{grant.port}{upstream_path}{query_suffix}"
        scheme = "https" if (websocket.url.scheme or "").lower() == "wss" else "http"
        forwarded_headers = _filter_request_headers(
            websocket.headers,
            plugin_id=plugin_id,
            grant=grant,
            scheme=scheme,
            strip_set=_WS_HANDSHAKE_STRIP_HEADERS,
            force_identity_encoding=False,
        )
        raw_scope_subs = websocket.scope.get("subprotocols")
        if raw_scope_subs:
            subprotocols = [str(s).strip() for s in raw_scope_subs if str(s).strip()] or None
        else:
            raw_subprotocols = websocket.headers.get("sec-websocket-protocol") or ""
            subprotocols = [
                item.strip()
                for item in raw_subprotocols.split(",")
                if item.strip()
            ] or None

        try:
            upstream_ws = await ws_client.connect(
                upstream_url,
                additional_headers=forwarded_headers,
                subprotocols=subprotocols,  # type: ignore[arg-type]
                open_timeout=DEFAULT_CONNECT_TIMEOUT,
                max_size=_WS_MAX_MESSAGE_BYTES,
                compression=None,
                close_timeout=_WS_CLOSE_TIMEOUT_SECONDS,
                proxy=None,
            )
        except ws_exc.InvalidStatus as exc:
            close_code = 4403 if getattr(exc.response, "status_code", None) in (401, 403) else 4502
            await websocket.close(code=close_code, reason="Upstream rejected WebSocket")
            return
        except Exception:
            await websocket.close(code=4502, reason="Upstream unavailable")
            return

        await websocket.accept(subprotocol=upstream_ws.subprotocol)
        accepted = True

        async def _client_to_upstream() -> tuple[str, int, str]:
            while True:
                msg = await websocket.receive()
                msg_type = msg.get("type")
                if msg_type == "websocket.disconnect":
                    return (
                        "client",
                        _clamp_ws_close_code(msg.get("code")),
                        _clamp_ws_close_reason(msg.get("reason")),
                    )
                if msg_type == "websocket.receive":
                    text_data = msg.get("text")
                    bytes_data = msg.get("bytes")
                    try:
                        if text_data is not None:
                            await upstream_ws.send(text_data)
                        elif bytes_data is not None:
                            await upstream_ws.send(bytes_data)
                    except ws_exc.ConnectionClosed as exc:
                        frame = exc.rcvd or exc.sent
                        code = frame.code if frame is not None else 1000
                        reason = frame.reason if frame is not None else ""
                        return ("upstream", _clamp_ws_close_code(code), _clamp_ws_close_reason(reason))

        async def _upstream_to_client() -> tuple[str, int, str]:
            try:
                async for payload in upstream_ws:
                    if isinstance(payload, bytes):
                        await websocket.send_bytes(payload)
                    else:
                        await websocket.send_text(str(payload))
            except ws_exc.ConnectionClosed as exc:
                frame = exc.rcvd or exc.sent
                code = frame.code if frame is not None else 1000
                reason = frame.reason if frame is not None else ""
                return ("upstream", _clamp_ws_close_code(code), _clamp_ws_close_reason(reason))
            return (
                "upstream",
                _clamp_ws_close_code(getattr(upstream_ws, "close_code", 1000)),
                _clamp_ws_close_reason(getattr(upstream_ws, "close_reason", "")),
            )

        c2u = asyncio.create_task(_client_to_upstream(), name=f"plugin-ws-c2u-{plugin_id}")
        u2c = asyncio.create_task(_upstream_to_client(), name=f"plugin-ws-u2c-{plugin_id}")
        initiator = "unknown"
        close_code = 1000
        close_reason = ""
        try:
            done, pending = await asyncio.wait(
                {c2u, u2c},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            for task in pending:
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    await task
            for task in done:
                with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect, Exception):
                    result = task.result()
                    if isinstance(result, tuple) and len(result) == 3:
                        initiator, close_code, close_reason = result
        finally:
            for task in (c2u, u2c):
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task

        if initiator == "upstream":
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    websocket.close(code=close_code, reason=close_reason),
                    timeout=_WS_CANCEL_CLOSE_TIMEOUT_SECONDS,
                )
        elif upstream_ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    upstream_ws.close(code=close_code, reason=close_reason),
                    timeout=_WS_CANCEL_CLOSE_TIMEOUT_SECONDS,
                )
    except asyncio.CancelledError:
        if upstream_ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    upstream_ws.close(code=1001, reason="Permission revoked or plugin stopped"),
                    timeout=_WS_CANCEL_CLOSE_TIMEOUT_SECONDS,
                )
        if accepted:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    websocket.close(code=1001, reason="Permission revoked or plugin stopped"),
                    timeout=_WS_CANCEL_CLOSE_TIMEOUT_SECONDS,
                )
        raise
    finally:
        if upstream_ws is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    upstream_ws.close(),
                    timeout=_WS_CANCEL_CLOSE_TIMEOUT_SECONDS,
                )
        if current_task is not None:
            plugin_service_registry.release_stream_slot(grant, current_task)


@router.websocket("/plugin/{plugin_id}/service")
async def proxy_plugin_service_ws_root(websocket: WebSocket, plugin_id: str) -> None:
    await _proxy_websocket(websocket, plugin_id, "")


@router.websocket("/plugin/{plugin_id}/service/{path:path}")
async def proxy_plugin_service_ws_path(websocket: WebSocket, plugin_id: str, path: str) -> None:
    await _proxy_websocket(websocket, plugin_id, path)


async def close_plugin_service_proxy() -> None:
    """Tear down all active service streams and HTTP connection pools on shutdown."""
    await plugin_service_registry.close_all()


router.include_router(mutation_router)
