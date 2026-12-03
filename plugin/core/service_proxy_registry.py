"""Process-local HTTP/SSE/WebSocket service grants and isolated client pools.

Each running plugin with ``[plugin.service] enabled = true`` receives a
per-instance token injected on forwarded requests as ``X-Neko-Plugin-Token``
and binds an isolated ``httpx.AsyncClient`` connection pool keyed by the
running instance. Restarting, stopping, or denying ``system.network:listen``
immediately cancels active long-lived streams (SSE/WebSocket), tears down or
blocks the pool on stop/restart, and prevents stale-instance forwarding.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.cookiejar import CookieJar
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    import concurrent.futures

    import httpx

SERVICE_TOKEN_HEADER = "X-Neko-Plugin-Token"
LISTEN_PERMISSION = "system.network:listen"
MAX_CONNECTIONS_PER_PLUGIN = 32
MAX_KEEPALIVE_CONNECTIONS_PER_PLUGIN = 16
MAX_STREAMS_PER_PLUGIN = 16
DEFAULT_CONNECT_TIMEOUT = 2.0
DEFAULT_READ_TIMEOUT = 60.0
DEFAULT_WRITE_TIMEOUT = 60.0
DEFAULT_POOL_TIMEOUT = 5.0

_CLOSING_TASKS: set[asyncio.Task] = set()
_CLOSING_FUTURES: set[concurrent.futures.Future] = set()


class _NullCookieJar(CookieJar):
    """No-op CookieJar preventing shared proxy clients from persisting or reusing Set-Cookie."""

    def extract_cookies(self, response, request) -> None:  # type: ignore[override]
        return

    def add_cookie_header(self, request) -> None:  # type: ignore[override]
        return

    def set_cookie(self, cookie) -> None:  # type: ignore[override]
        return

    def set_cookie_if_ok(self, cookie, request) -> None:  # type: ignore[override]
        return


def _is_reserved_host_port(port: int) -> bool:
    """Reject host service ports so a plugin cannot induce self-proxy loops or internal SSRF."""
    from config import (
        MAIN_SERVER_PORT,
        MEMORY_SERVER_PORT,
        MONITOR_SERVER_PORT,
        TOOL_SERVER_PORT,
        USER_PLUGIN_SERVER_PORT,
    )
    from config.network import resolve_user_plugin_base

    reserved: set[int] = {
        int(MAIN_SERVER_PORT),
        int(MEMORY_SERVER_PORT),
        int(MONITOR_SERVER_PORT),
        int(TOOL_SERVER_PORT),
        int(USER_PLUGIN_SERVER_PORT),
    }
    try:
        dynamic_port = urlsplit(resolve_user_plugin_base()).port
        if dynamic_port:
            reserved.add(int(dynamic_port))
    except Exception:
        pass
    return port in reserved


@dataclass(slots=True, repr=False)
class ServiceGrant:
    """Active reverse-proxy target for a single running plugin instance."""

    plugin_id: str
    token: str
    is_alive: Callable[[], bool]
    websocket_enabled: bool = False
    port: int | None = None
    http_client: httpx.AsyncClient | None = None
    http_client_loop: asyncio.AbstractEventLoop | None = None
    active_streams: set[asyncio.Task] = field(default_factory=set)


def _track_close_task(task: asyncio.Task) -> None:
    _CLOSING_TASKS.add(task)
    task.add_done_callback(_CLOSING_TASKS.discard)


def _track_close_future(fut: concurrent.futures.Future) -> None:
    _CLOSING_FUTURES.add(fut)
    fut.add_done_callback(_CLOSING_FUTURES.discard)


def _schedule_client_close(
    client: httpx.AsyncClient | None,
    loop: asyncio.AbstractEventLoop | None,
) -> None:
    if client is None or client.is_closed:
        return
    if loop is not None and not loop.is_closed() and loop.is_running():
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is loop:
            _track_close_task(loop.create_task(client.aclose()))
            return

        coro = client.aclose()
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:
            coro.close()
            return
        _track_close_future(fut)
        return
    if loop is None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is not None and running_loop.is_running():
            _track_close_task(running_loop.create_task(client.aclose()))


class PluginServiceRegistry:
    """Thread-safe registry mapping plugin ids to active local service grants."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._grants: dict[str, ServiceGrant] = {}
        self._plugin_tokens: dict[str, str] = {}

    def issue(
        self,
        plugin_id: str,
        is_alive: Callable[[], bool],
        *,
        websocket_enabled: bool = False,
    ) -> str:
        """Issue a fresh per-instance service token and replace any prior grant."""
        if not isinstance(plugin_id, str) or not plugin_id.strip():
            raise ValueError("plugin_id must be a non-empty string")
        if not callable(is_alive):
            raise TypeError("is_alive must be callable")
        token = secrets.token_urlsafe(32)
        with self._lock:
            old_token = self._plugin_tokens.get(plugin_id)
            old_grant = self._grants.pop(old_token, None) if old_token is not None else None
            self._grants[token] = ServiceGrant(
                plugin_id=plugin_id,
                token=token,
                is_alive=is_alive,
                websocket_enabled=bool(websocket_enabled),
            )
            self._plugin_tokens[plugin_id] = token
            old_streams = tuple(old_grant.active_streams) if old_grant is not None else ()
            old_client = old_grant.http_client if old_grant is not None else None
            old_loop = old_grant.http_client_loop if old_grant is not None else None
            if old_grant is not None:
                old_grant.active_streams.clear()
                old_grant.http_client = None
                old_grant.http_client_loop = None
        self._cancel_tasks(old_streams)
        _schedule_client_close(old_client, old_loop)
        return token

    def bind_port(self, plugin_id: str, token: str, port: int) -> bool:
        """Record the plugin's bound loopback port for its current live token."""
        if (
            isinstance(port, bool)
            or not isinstance(port, int)
            or not 1 <= port <= 65535
            or _is_reserved_host_port(port)
        ):
            return False
        with self._lock:
            current_token = self._plugin_tokens.get(plugin_id)
            if not token or current_token != token:
                return False
            grant = self._grants.get(token)
            if grant is None:
                return False
            grant.port = port
            return True

    def unbind_port(self, plugin_id: str, token: str) -> bool:
        """Clear a bound port without revoking the instance token, tearing down streams/pool."""
        with self._lock:
            current_token = self._plugin_tokens.get(plugin_id)
            if not token or current_token != token:
                return False
            grant = self._grants.get(token)
            if grant is None:
                return False
            grant.port = None
            tasks = tuple(grant.active_streams)
            client = grant.http_client
            loop = grant.http_client_loop
            grant.active_streams.clear()
            grant.http_client = None
            grant.http_client_loop = None
        self._cancel_tasks(tasks)
        _schedule_client_close(client, loop)
        return True

    def revoke(self, token: str) -> None:
        """Revoke precisely this token, tearing down streams and HTTP client."""
        if not token:
            return
        with self._lock:
            grant = self._grants.pop(token, None)
            if grant is None:
                return
            if self._plugin_tokens.get(grant.plugin_id) == token:
                del self._plugin_tokens[grant.plugin_id]
            tasks = tuple(grant.active_streams)
            client = grant.http_client
            loop = grant.http_client_loop
            grant.active_streams.clear()
            grant.http_client = None
            grant.http_client_loop = None
        self._cancel_tasks(tasks)
        _schedule_client_close(client, loop)

    def cancel_active_streams(self, plugin_id: str) -> None:
        """Cancel active SSE/WebSocket stream tasks for ``plugin_id`` without revoking the grant."""
        with self._lock:
            token = self._plugin_tokens.get(plugin_id)
            grant = self._grants.get(token) if token else None
            tasks = tuple(grant.active_streams) if grant is not None else ()
            if grant is not None:
                grant.active_streams.clear()
        self._cancel_tasks(tasks)

    def active_plugin_ids(self) -> tuple[str, ...]:
        """Return plugin IDs that currently hold an active grant."""
        with self._lock:
            return tuple(self._plugin_tokens.keys())

    def resolve(self, plugin_id: str) -> ServiceGrant | None:
        """Return the live, port-bound grant for ``plugin_id``, else ``None``."""
        with self._lock:
            token = self._plugin_tokens.get(plugin_id)
            grant = self._grants.get(token) if token else None
        if grant is None:
            return None
        # Check liveness outside the lock: Process.is_alive() must never block under RLock.
        try:
            alive = bool(grant.is_alive())
        except Exception:
            alive = False
        if not alive:
            self.revoke(grant.token)
            return None
        with self._lock:
            if self._grants.get(grant.token) is not grant or grant.port is None:
                return None
        return grant

    def get_http_client(self, grant: ServiceGrant) -> httpx.AsyncClient:
        """Return this grant's isolated loopback ``httpx.AsyncClient`` on the current event loop."""
        import httpx

        loop = asyncio.get_running_loop()
        stale_client: httpx.AsyncClient | None = None
        stale_loop: asyncio.AbstractEventLoop | None = None
        with self._lock:
            if self._grants.get(grant.token) is not grant:
                raise RuntimeError("Plugin service grant has been revoked")
            if (
                grant.http_client is not None
                and not grant.http_client.is_closed
                and grant.http_client_loop is loop
            ):
                return grant.http_client
            if grant.http_client is not None and not grant.http_client.is_closed:
                stale_client = grant.http_client
                stale_loop = grant.http_client_loop
            client = httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                cookies=_NullCookieJar(),
                limits=httpx.Limits(
                    max_connections=MAX_CONNECTIONS_PER_PLUGIN,
                    max_keepalive_connections=MAX_KEEPALIVE_CONNECTIONS_PER_PLUGIN,
                ),
                timeout=httpx.Timeout(
                    connect=DEFAULT_CONNECT_TIMEOUT,
                    read=DEFAULT_READ_TIMEOUT,
                    write=DEFAULT_WRITE_TIMEOUT,
                    pool=DEFAULT_POOL_TIMEOUT,
                ),
            )
            grant.http_client = client
            grant.http_client_loop = loop
        if stale_client is not None:
            _schedule_client_close(stale_client, stale_loop)
        return client

    def is_current_token(self, plugin_id: str, token: str) -> bool:
        """Return whether ``token`` matches the currently active grant for ``plugin_id``."""
        with self._lock:
            return bool(token) and self._plugin_tokens.get(plugin_id) == token

    def acquire_stream_slot_status(self, grant: ServiceGrant, task: asyncio.Task) -> str:
        """Acquire a stream slot, distinguishing ``'ok'``, ``'inactive'``, and ``'limit'``."""
        with self._lock:
            if self._grants.get(grant.token) is not grant or grant.port is None:
                return "inactive"
            grant.active_streams = {t for t in grant.active_streams if not t.done()}
            if len(grant.active_streams) >= MAX_STREAMS_PER_PLUGIN:
                return "limit"
            grant.active_streams.add(task)
            return "ok"

    def acquire_stream_slot(self, grant: ServiceGrant, task: asyncio.Task) -> bool:
        """Track a long-lived SSE or WebSocket task within per-plugin concurrency bounds."""
        return self.acquire_stream_slot_status(grant, task) == "ok"

    def release_stream_slot(self, grant: ServiceGrant, task: asyncio.Task) -> None:
        with self._lock:
            grant.active_streams.discard(task)

    async def close_all(self) -> None:
        """Cancel all active streams and await closing all isolated plugin HTTP pools."""
        with self._lock:
            grants = list(self._grants.values())
            self._grants.clear()
            self._plugin_tokens.clear()
            tasks: list[asyncio.Task] = []
            clients: list[tuple[httpx.AsyncClient, asyncio.AbstractEventLoop | None]] = []
            for grant in grants:
                tasks.extend(grant.active_streams)
                grant.active_streams.clear()
                if grant.http_client is not None and not grant.http_client.is_closed:
                    clients.append((grant.http_client, grant.http_client_loop))
                grant.http_client = None
                grant.http_client_loop = None
        self._cancel_tasks(tasks)
        running = asyncio.get_running_loop()
        same_loop_tasks = [t for t in tasks if not t.done() and t.get_loop() is running]
        if same_loop_tasks:
            await asyncio.wait(same_loop_tasks, timeout=2.0)
        for client, client_loop in clients:
            if client_loop is None or client_loop is running:
                try:
                    await client.aclose()
                except Exception:
                    pass
            else:
                _schedule_client_close(client, client_loop)
        pending_closes = [t for t in tuple(_CLOSING_TASKS) if not t.done()]
        same_loop_closes = [t for t in pending_closes if t.get_loop() is running]
        if same_loop_closes:
            await asyncio.wait(same_loop_closes, timeout=2.0)
        other_loop_closes = [t for t in pending_closes if t.get_loop() is not running and not t.done()]
        pending_futures = [f for f in tuple(_CLOSING_FUTURES) if not f.done()]
        if other_loop_closes or pending_futures:
            import concurrent.futures

            async def _wait_remote_task(target: asyncio.Task) -> None:
                await asyncio.shield(target)

            for task in other_loop_closes:
                loop = task.get_loop()
                if loop.is_closed() or not loop.is_running():
                    continue
                try:
                    fut = asyncio.run_coroutine_threadsafe(_wait_remote_task(task), loop)
                    await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2.0)
                except (TimeoutError, RuntimeError, concurrent.futures.CancelledError, Exception):
                    pass
            for fut in pending_futures:
                try:
                    await asyncio.wait_for(asyncio.wrap_future(fut), timeout=2.0)
                except (TimeoutError, RuntimeError, concurrent.futures.CancelledError, Exception):
                    pass

    @staticmethod
    def _cancel_tasks(tasks: tuple[asyncio.Task, ...] | list[asyncio.Task]) -> None:
        for task in tasks:
            if task.done():
                continue
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def _reset_after_fork(self) -> None:
        self._lock = threading.RLock()
        self._grants.clear()
        self._plugin_tokens.clear()


plugin_service_registry = PluginServiceRegistry()


def _scrub_inherited_service_registry() -> None:
    plugin_service_registry._reset_after_fork()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_scrub_inherited_service_registry)


__all__ = [
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_POOL_TIMEOUT",
    "DEFAULT_READ_TIMEOUT",
    "DEFAULT_WRITE_TIMEOUT",
    "LISTEN_PERMISSION",
    "MAX_CONNECTIONS_PER_PLUGIN",
    "MAX_KEEPALIVE_CONNECTIONS_PER_PLUGIN",
    "MAX_STREAMS_PER_PLUGIN",
    "PLUGIN_SERVICE_REGISTRY",
    "PluginServiceRegistry",
    "SERVICE_TOKEN_HEADER",
    "ServiceGrant",
    "plugin_service_registry",
]
PLUGIN_SERVICE_REGISTRY = plugin_service_registry
