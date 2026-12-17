"""SDK facade and managed ASGI runner for plugin-local HTTP/SSE/WebSocket services.

A plugin declares ``[plugin.service] enabled = true`` in ``plugin.toml`` and
exposes an ASGI app factory via ``@service.asgi()`` (or binds an external
loopback server port via ``self.service.bind_port(port)``). The host routes
browser and local calls through ``/plugin/{plugin_id}/service/...`` while
injecting a per-instance ``X-Neko-Plugin-Token`` header validated before the
inner ASGI app receives any HTTP or WebSocket scope.
"""

from __future__ import annotations

import asyncio
import hmac
import inspect
import socket
import sys
import threading
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, TypeVar
from urllib.parse import quote, urlsplit

F = TypeVar("F", bound=Callable[..., object])

SERVICE_ASGI_META_ATTR = "__neko_service_asgi__"
SERVICE_TOKEN_HEADER = "X-Neko-Plugin-Token"
LISTEN_PERMISSION = "system.network:listen"
_STARTUP_WAIT_TIMEOUT_SECONDS = 10.0
_SHUTDOWN_WAIT_TIMEOUT_SECONDS = 1.2


def _sync_service_meta_to_wrapped(fn: Callable[..., object], attr: str, meta: dict[str, Any]) -> None:
    current: Any = fn
    seen: set[int] = set()
    while callable(current) and id(current) not in seen:
        seen.add(id(current))
        try:
            setattr(current, attr, dict(meta))
        except Exception:
            pass
        current = getattr(current, "__wrapped__", None)


def asgi() -> Callable[[F], F]:
    """Mark a plugin method returning a FastAPI / Starlette / ASGI application."""

    def decorator(fn: F) -> F:
        _sync_service_meta_to_wrapped(fn, SERVICE_ASGI_META_ATTR, {"kind": "asgi"})
        return fn

    return decorator


def find_asgi_provider(instance: object) -> Callable[..., object] | None:
    """Return the bound ``@service.asgi()`` method on ``instance``, if any."""
    cls = type(instance)
    inst_dict = getattr(instance, "__dict__", {})
    for name in dir(cls):
        if name.startswith("__") and name.endswith("__"):
            continue
        static_attr = inspect.getattr_static(cls, name, None)
        raw_static = getattr(static_attr, "__func__", static_attr)
        has_meta = (
            getattr(static_attr, SERVICE_ASGI_META_ATTR, None) is not None
            or getattr(raw_static, SERVICE_ASGI_META_ATTR, None) is not None
        )
        if not has_meta and name in inst_dict:
            inst_val = inst_dict[name]
            raw_inst = getattr(inst_val, "__func__", inst_val)
            has_meta = (
                getattr(inst_val, SERVICE_ASGI_META_ATTR, None) is not None
                or getattr(raw_inst, SERVICE_ASGI_META_ATTR, None) is not None
            )
        if not has_meta:
            continue
        try:
            member = getattr(instance, name)
        except Exception:
            continue
        if callable(member):
            return member
    return None


def _extract_header(headers: Iterable[tuple[bytes, bytes]] | None, target_name: bytes) -> str:
    if not headers:
        return ""
    for raw_name, raw_value in headers:
        if raw_name.lower() == target_name:
            try:
                return raw_value.decode("latin-1").strip()
            except Exception:
                return ""
    return ""


def _extract_valid_forwarded_host(headers: Iterable[tuple[bytes, bytes]] | None) -> bytes | None:
    raw = _extract_header(headers, b"x-forwarded-host")
    if not raw:
        return None
    candidate = raw.split(",", 1)[0].strip()
    if not candidate:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in candidate):
        return None
    if any(ch in candidate for ch in ("/", "\\", "@", "?", "#")):
        return None
    try:
        parsed = urlsplit(f"http://{candidate}")
        _ = parsed.port
        host_bytes = candidate.encode("latin-1")
    except (ValueError, UnicodeEncodeError):
        return None
    if not parsed.hostname or parsed.netloc != candidate:
        return None
    return host_bytes


def _extract_forwarded_proto(headers: Iterable[tuple[bytes, bytes]] | None) -> str | None:
    raw = _extract_header(headers, b"x-forwarded-proto")
    if not raw:
        return None
    candidate = raw.split(",", 1)[0].strip().lower()
    return candidate or None


class TokenAuthAsgiMiddleware:
    """Enforce per-instance ``X-Neko-Plugin-Token`` and inject ``root_path``."""

    def __init__(
        self,
        app: Any,
        *,
        expected_token: str,
        root_path: str = "",
    ) -> None:
        self._app = app
        self._expected_bytes = expected_token.encode("utf-8")
        self._root_path = root_path.rstrip("/")

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        if not self._expected_bytes:
            await self._deny(scope_type, send, method=str(scope.get("method") or ""))
            return

        raw_headers = scope.get("headers") or ()
        presented = _extract_header(raw_headers, b"x-neko-plugin-token")
        try:
            presented_bytes = presented.encode("utf-8")
        except Exception:
            presented_bytes = b""

        if not presented_bytes or not hmac.compare_digest(presented_bytes, self._expected_bytes):
            await self._deny(scope_type, send, method=str(scope.get("method") or ""))
            return

        forwarded_host = _extract_valid_forwarded_host(raw_headers)
        forwarded_proto = _extract_forwarded_proto(raw_headers)
        stripped_headers: list[tuple[bytes, bytes]] = []
        replaced_host = False
        for k, v in raw_headers:
            kl = k.lower()
            if kl == b"x-neko-plugin-token":
                continue
            if kl == b"host" and forwarded_host is not None:
                if not replaced_host:
                    stripped_headers.append((b"host", forwarded_host))
                    replaced_host = True
                continue
            stripped_headers.append((k, v))
        if forwarded_host is not None and not replaced_host:
            stripped_headers.append((b"host", forwarded_host))

        updated_scope = {**scope, "headers": stripped_headers}
        if forwarded_proto is not None:
            if scope_type == "http" and forwarded_proto in {"http", "https"}:
                updated_scope["scheme"] = forwarded_proto
            elif scope_type == "websocket" and forwarded_proto in {"http", "https", "ws", "wss"}:
                updated_scope["scheme"] = "wss" if forwarded_proto in {"https", "wss"} else "ws"
        # Design decision (complete ASGI mount contract, matching `uvicorn --root-path`):
        # Once X-Neko-Plugin-Token proves the request came from N.E.K.O's prefix-stripping
        # reverse proxy, `Host`/`scheme` and `root_path` + `path` (`raw_path`) must be
        # restored together as one atomic unit. Setting `root_path` without prepending it
        # to `scope["path"]` violates the ASGI 2.3 HTTP/WS scope invariant, causing
        # Starlette/FastAPI `request.url` and `redirect_slashes` (307) to drop the mount
        # prefix while `url_for()` includes it. With both populated, ASGI routers strip
        # `root_path` for route matching while `request.url`, `url_for()`, `redirect_slashes`,
        # and OpenAPI `/docs` all agree on the canonical public URL.
        if self._root_path and not str(scope.get("root_path") or ""):
            updated_scope["root_path"] = self._root_path
            orig_path = str(scope.get("path") or "/")
            norm_path = orig_path if orig_path.startswith("/") else f"/{orig_path}"
            updated_scope["path"] = f"{self._root_path}{norm_path}"
            raw_path = scope.get("raw_path")
            if isinstance(raw_path, (bytes, bytearray)):
                raw_bytes = bytes(raw_path)
                norm_raw = raw_bytes if raw_bytes.startswith(b"/") else b"/" + raw_bytes
                updated_scope["raw_path"] = self._root_path.encode("utf-8") + norm_raw

        await self._app(updated_scope, receive, send)

    @staticmethod
    async def _deny(
        scope_type: str,
        send: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        method: str = "",
    ) -> None:
        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 4403, "reason": "Forbidden"})
            return
        body = b"" if method.upper() == "HEAD" else b'{"detail":"Forbidden"}'
        content_len = str(len(b'{"detail":"Forbidden"}') if method.upper() == "HEAD" else len(body))
        await send({
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", content_len.encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})


class ManagedAsgiServer:
    """Runs an ASGI app inside a dedicated daemon thread bound to ``127.0.0.1:0``."""

    def __init__(
        self,
        app: Any,
        *,
        plugin_id: str,
        expected_token: str,
        root_path: str = "",
        logger: Any = None,
        on_exit: Callable[[], None] | None = None,
    ) -> None:
        self._plugin_id = plugin_id
        self._logger = logger
        self._on_exit = on_exit
        self._wrapped_app = TokenAuthAsgiMiddleware(
            app,
            expected_token=expected_token,
            root_path=root_path,
        )
        self._sock: socket.socket | None = None
        self.port: int = 0
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._startup_error: BaseException | None = None
        self._stopping = False
        self._state_lock = threading.Lock()

    def start(self, *, timeout: float = _STARTUP_WAIT_TIMEOUT_SECONDS) -> int:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return self.port
            if self._stopping:
                return 0

        import uvicorn

        self._ready.clear()
        self._startup_error = None

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            sock.setblocking(False)
            self.port = int(sock.getsockname()[1])
        except Exception:
            try:
                sock.close()
            except Exception:
                pass
            raise

        self._sock = sock
        ready = self._ready
        outer = self

        class _PluginUvicornServer(uvicorn.Server):
            def install_signal_handlers(self) -> None:
                return

            async def startup(self, sockets: list[socket.socket] | None = None) -> None:
                try:
                    await super().startup(sockets=sockets)
                except SystemExit as exc:
                    err = RuntimeError(f"ASGI server startup aborted (exit={exc.code})")
                    outer._startup_error = err
                    ready.set()
                    raise err from exc
                except BaseException as exc:
                    outer._startup_error = exc
                    ready.set()
                    raise
                if self.should_exit or not self.started:
                    outer._startup_error = RuntimeError("ASGI server failed to finish startup")
                ready.set()

        config = uvicorn.Config(
            self._wrapped_app,
            host="127.0.0.1",
            port=self.port,
            log_config=None,
            access_log=False,
            lifespan="auto",
            timeout_graceful_shutdown=1.0,
        )
        server = _PluginUvicornServer(config)

        def _serve() -> None:
            try:
                asyncio.run(server.serve(sockets=[sock]))
            except BaseException as exc:
                if not ready.is_set():
                    outer._startup_error = exc
                    ready.set()
                elif outer._logger is not None:
                    outer._logger.warning(
                        "[PluginService] ASGI server exited unexpectedly: err_type={}",
                        type(exc).__name__,
                    )
            finally:
                if not ready.is_set():
                    outer._startup_error = outer._startup_error or RuntimeError("ASGI server exited during startup")
                    ready.set()
                try:
                    sock.close()
                except Exception:
                    pass
                if not outer._stopping and outer._on_exit is not None:
                    try:
                        outer._on_exit()
                    except Exception:
                        pass

        thread = threading.Thread(
            target=_serve,
            name=f"plugin-service-{self._plugin_id}",
            daemon=True,
        )
        with self._state_lock:
            if self._stopping:
                self._sock = None
                self._server = None
                try:
                    sock.close()
                except Exception:
                    pass
                return 0
            self._server = server
            self._thread = thread
        thread.start()

        if not ready.wait(timeout=max(0.1, float(timeout))):
            self.stop(timeout=_SHUTDOWN_WAIT_TIMEOUT_SECONDS)
            raise TimeoutError(f"Plugin '{self._plugin_id}' ASGI service timed out starting up")

        if self._startup_error is not None:
            err = self._startup_error
            self.stop(timeout=_SHUTDOWN_WAIT_TIMEOUT_SECONDS)
            raise err

        return self.port

    def stop(self, *, timeout: float = _SHUTDOWN_WAIT_TIMEOUT_SECONDS) -> bool:
        with self._state_lock:
            self._stopping = True
            server = self._server
            thread = self._thread
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.1, float(timeout)))
        if thread is not None and thread.is_alive() and server is not None:
            server.force_exit = True
            thread.join(timeout=0.5)
        stopped = thread is None or not thread.is_alive()
        if stopped:
            sock = self._sock
            self._sock = None
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        return stopped

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


class PluginServiceFacade:
    """Developer-facing ``self.service`` facade on :class:`NekoPluginBase`."""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin
        self._lock = threading.Lock()
        self._emit_lock = threading.Lock()
        self._bound_port: int | None = None
        self._managed_server: ManagedAsgiServer | None = None
        self._unstopped_server: ManagedAsgiServer | None = None

    @property
    def _ctx(self) -> Any:
        host_ctx = getattr(self._plugin, "_host_ctx", None)
        return host_ctx if host_ctx is not None else getattr(self._plugin, "ctx", None)

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._ctx, "_service_enabled", False))

    @property
    def websocket_enabled(self) -> bool:
        return bool(getattr(self._ctx, "_service_websocket", False))

    @property
    def public_path(self) -> str:
        ctx = self._ctx
        explicit = getattr(ctx, "_service_public_path", "")
        if isinstance(explicit, str) and explicit:
            return explicit if explicit.endswith("/") else f"{explicit}/"
        plugin_id = str(getattr(self._plugin, "plugin_id", "plugin"))
        return f"/plugin/{quote(plugin_id, safe='')}/service/"

    @property
    def url(self) -> str:
        ctx = self._ctx
        base = str(getattr(ctx, "_service_host_base_url", "") or "").rstrip("/")
        path = self.public_path
        return f"{base}{path}" if base else path

    @property
    def token(self) -> str:
        return str(getattr(self._ctx, "_service_token", "") or "")

    @property
    def local_port(self) -> int | None:
        with self._lock:
            return self._bound_port

    def _emit_port_update(self, port: int | None) -> None:
        notifier = getattr(self._plugin, "_notify_host_comm", None)
        if callable(notifier):
            notifier({
                "type": "SERVICE_PORT_UPDATE",
                "plugin_id": getattr(self._plugin, "plugin_id", ""),
                "port": port,
                "token": self.token,
            })

    def _publish_current_port(self) -> None:
        with self._emit_lock:
            with self._lock:
                port = self._bound_port
            self._emit_port_update(port)

    def _unbind_port_on_exit(self, server: ManagedAsgiServer | None = None) -> None:
        changed = False
        with self._lock:
            if server is not None and self._managed_server is not server:
                if self._unstopped_server is server and not server.is_alive():
                    self._unstopped_server = None
                return
            if self._managed_server is None:
                return
            self._managed_server = None
            self._bound_port = None
            changed = True
        if changed:
            self._publish_current_port()

    def bind_port(self, port: int) -> None:
        """Bind a plugin-started loopback server port to the host reverse proxy."""
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"Service port must be an integer in 1..65535, got {port!r}")
        if not self.enabled:
            raise RuntimeError(
                "Plugin service is not enabled; declare [plugin.service] enabled = true in plugin.toml"
            )
        old_server: ManagedAsgiServer | None
        with self._lock:
            old_server = self._managed_server
            self._managed_server = None
            self._bound_port = port
            if old_server is not None:
                self._unstopped_server = old_server
        if old_server is not None:
            if old_server.stop() or not old_server.is_alive():
                with self._lock:
                    if self._unstopped_server is old_server:
                        self._unstopped_server = None
        self._publish_current_port()

    def _permission_denied(self) -> bool:
        ctx = self._ctx
        if bool(getattr(ctx, "_service_permission_checks_disabled", False)):
            return False
        perms = getattr(ctx, "permissions", None)
        if perms is None:
            return False
        try:
            state = perms.get(LISTEN_PERMISSION)
            return getattr(state, "status", None) == "denied"
        except Exception:
            return False

    async def _start_managed_asgi_if_declared(self) -> int | None:
        if not self.enabled:
            return None
        with self._lock:
            if self._bound_port is not None:
                return self._bound_port
            if self._managed_server is not None and self._managed_server.is_alive():
                return self._managed_server.port or None
            if self._unstopped_server is not None:
                if self._unstopped_server.is_alive():
                    raise RuntimeError(
                        f"Plugin '{getattr(self._plugin, 'plugin_id', '')}' previous ASGI service thread did not finish stopping"
                    )
                self._unstopped_server = None
        provider = find_asgi_provider(self._plugin)
        if provider is None:
            return None
        if self._permission_denied():
            logger = getattr(self._plugin, "logger", None)
            if logger is not None:
                logger.info(
                    "Plugin '{}' service disabled because '{}' is denied",
                    getattr(self._plugin, "plugin_id", ""),
                    LISTEN_PERMISSION,
                )
            return None

        app = provider()
        if inspect.isawaitable(app):
            app = await app
        if app is None:
            return None

        exit_state = {"exited": False}
        server_holder: list[ManagedAsgiServer] = []

        def _on_server_exit() -> None:
            exit_state["exited"] = True
            self._unbind_port_on_exit(server_holder[0] if server_holder else None)

        server = ManagedAsgiServer(
            app,
            plugin_id=str(getattr(self._plugin, "plugin_id", "plugin")),
            expected_token=self.token,
            root_path=self.public_path,
            logger=getattr(self._plugin, "logger", None),
            on_exit=_on_server_exit,
        )
        server_holder.append(server)
        with self._lock:
            if self._bound_port is not None:
                return self._bound_port
            self._managed_server = server

        try:
            port = await asyncio.to_thread(server.start)
        except BaseException:
            stopped = await asyncio.to_thread(server.stop, timeout=_SHUTDOWN_WAIT_TIMEOUT_SECONDS)
            with self._lock:
                if self._managed_server is server:
                    self._managed_server = None
                if not stopped and server.is_alive():
                    self._unstopped_server = server
            raise

        committed = False
        with self._lock:
            if self._managed_server is server and not exit_state["exited"] and port > 0:
                self._bound_port = port
                committed = True
        if not committed:
            stopped = await asyncio.to_thread(server.stop, timeout=_SHUTDOWN_WAIT_TIMEOUT_SECONDS)
            if not stopped and server.is_alive():
                with self._lock:
                    self._unstopped_server = server
            return None
        self._publish_current_port()
        return port

    def _stop_managed_asgi(self, *, timeout: float = _SHUTDOWN_WAIT_TIMEOUT_SECONDS) -> None:
        with self._lock:
            server = self._managed_server
            self._managed_server = None
            if server is not None:
                self._bound_port = None
                self._unstopped_server = server
        if server is not None:
            if server.stop(timeout=timeout) or not server.is_alive():
                with self._lock:
                    if self._unstopped_server is server:
                        self._unstopped_server = None

    async def _sync_permission_state(self) -> None:
        if not self.enabled:
            return
        if self._permission_denied():
            has_managed = False
            with self._lock:
                has_managed = self._managed_server is not None
            if has_managed:
                await asyncio.to_thread(self._stop_managed_asgi)
                self._publish_current_port()
            return
        if not bool(getattr(self._ctx, "_service_startup_ok", True)):
            return
        await self._start_managed_asgi_if_declared()


def collect_service_provider_names(cls: type) -> list[str]:
    """Static metadata helper listing ``@service.asgi()`` method names on a plugin class."""
    names: list[str] = []
    for name in dir(cls):
        if name.startswith("__") and name.endswith("__"):
            continue
        member = getattr(cls, name, None)
        if member is not None and getattr(member, SERVICE_ASGI_META_ATTR, None) is not None:
            names.append(name)
    return names


__all__ = [
    "LISTEN_PERMISSION",
    "ManagedAsgiServer",
    "PluginServiceFacade",
    "SERVICE_ASGI_META_ATTR",
    "SERVICE_TOKEN_HEADER",
    "TokenAuthAsgiMiddleware",
    "asgi",
    "collect_service_provider_names",
    "find_asgi_provider",
]
