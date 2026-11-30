from __future__ import annotations

import asyncio
import concurrent.futures
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from plugin.logging_config import logger
from plugin.message_plane.rpc_auth import mint_rpc_token, rpc_auth_secret as _default_rpc_auth_secret


@dataclass(frozen=True)
class MessagePlaneEndpoints:
    rpc: str
    pub: str
    ingest: str


class MessagePlaneRunner:
    def start(self) -> MessagePlaneEndpoints:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def health_check(self, *, timeout_s: float = 1.0) -> bool:
        raise NotImplementedError

    def is_alive(self) -> bool:
        """Whether the plane's own threads are still running.

        Separates "started, not answering probes yet" from "the threads are
        gone" -- a health probe alone cannot, since both answer ``False``, and a
        caller that keeps a dead runner because it might still be starting keeps
        it forever. Defaults to ``True`` ("cannot tell, assume it is coming up")
        so an implementation without thread state is not retired on a slow probe.
        """
        return True


def _parse_wait_tcp_target(endpoint: str) -> tuple[str, int] | None:
    ep = str(endpoint)
    if not ep.startswith("tcp://"):
        return None
    rest = ep[len("tcp://") :]
    if ":" not in rest:
        return None
    host, port_s = rest.rsplit(":", 1)
    host = host.strip() or "127.0.0.1"
    try:
        port = int(port_s)
    except Exception:
        return None
    if port <= 0 or port > 65535:
        return None
    return host, port


def _wait_tcp_ready(endpoint: str, *, timeout_s: float = 2.0) -> bool:
    # Blocking TCP readiness probe. Safe to call from a dedicated thread (e.g. runner startup
    # thread), but NOT from an asyncio event-loop thread — use ``_wait_tcp_ready_async`` there.
    target = _parse_wait_tcp_target(endpoint)
    if target is None:
        # Non-tcp endpoint or malformed port: preserve original "assume ready" behavior.
        return True
    host, port = target

    deadline = time.time() + max(0.0, float(timeout_s))
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return True
        except Exception:
            try:
                time.sleep(0.05)
            except Exception:
                pass
    return False


async def _wait_tcp_ready_async(endpoint: str, *, timeout_s: float = 2.0) -> bool:
    # Non-blocking equivalent of ``_wait_tcp_ready`` for use inside an asyncio event loop.
    # Same semantics: 0.2s per-attempt connect timeout, 0.05s retry interval, ``timeout_s``
    # overall deadline, returns True on first successful connect else False.
    target = _parse_wait_tcp_target(endpoint)
    if target is None:
        return True
    host, port = target

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, float(timeout_s))
    while loop.time() < deadline:
        remaining = deadline - loop.time()
        attempt_timeout = 0.2 if remaining > 0.2 else max(remaining, 0.0)
        if attempt_timeout <= 0.0:
            break
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=attempt_timeout
            )
            return True
        except (asyncio.TimeoutError, OSError, ConnectionError):
            # Expected during readiness probe: endpoint not yet listening — retry until deadline.
            pass
        except Exception:
            # Belt-and-suspenders: don't let an unexpected error kill the retry loop.
            pass
        finally:
            if writer is not None:
                try:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:
                        pass
                except Exception:
                    pass
        try:
            await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception:
            # asyncio.sleep should only raise CancelledError; swallow anything else to keep retrying.
            pass
    return False


def _rpc_health_check(
    endpoint: str,
    *,
    timeout_s: float = 1.0,
    auth_token: str | None = None,
) -> bool:
    try:
        from plugin.core.message_plane_transport import MessagePlaneRpcClient
    except Exception:
        return False

    resolved_auth_token = auth_token or mint_rpc_token("server")

    def _check_once() -> bool:
        rpc = MessagePlaneRpcClient(
            plugin_id="server",
            endpoint=str(endpoint),
            auth_token=resolved_auth_token,
        )
        resp = rpc.request(op="health", args={}, timeout=float(timeout_s))
        # request() should be sync here; if a coroutine leaks out, treat as unhealthy.
        if asyncio.iscoroutine(resp):
            resp.close()
            return False
        if not isinstance(resp, dict):
            return False
        if not resp.get("ok"):
            return False
        return True

    try:
        asyncio.get_running_loop()
        in_event_loop = True
    except RuntimeError:
        in_event_loop = False

    try:
        if in_event_loop:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(_check_once)
                return bool(fut.result(timeout=max(float(timeout_s), 0.1) + 0.5))
        return _check_once()
    except Exception:
        return False


@dataclass
class _RpcShutdownState:
    pub_srv: Any = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    exited: bool = False
    defer_pub_close: bool = False
    done_event: threading.Event = field(default_factory=threading.Event)


def _pub_socket_still_open(pub_srv: Any) -> bool:
    if pub_srv is None:
        return False
    check = getattr(pub_srv, "is_socket_closed", None)
    if callable(check):
        return not bool(check())
    return False


class PythonMessagePlaneRunner(MessagePlaneRunner):
    def __init__(
        self,
        *,
        endpoints: MessagePlaneEndpoints,
        auth_token: str,
        on_record_accepted: Callable[[dict[str, Any]], None] | None = None,
        rpc_auth_secret: str | None = None,
    ) -> None:
        self._endpoints = endpoints
        self._on_record_accepted = on_record_accepted
        # Injected rather than read from a global: the plane must only accept
        # writes from the process that started it.
        self._auth_token = str(auth_token or "").strip()
        if not self._auth_token:
            raise ValueError("message-plane runner requires an ingest auth token")
        self._rpc_auth_secret = (
            str(rpc_auth_secret).strip()
            if rpc_auth_secret is not None and str(rpc_auth_secret).strip()
            else _default_rpc_auth_secret()
        )

        self._thread: threading.Thread | None = None
        self._ingest_thread: threading.Thread | None = None
        self._rpc = None
        self._ingest = None
        self._pub = None
        self._stores = None
        self._rpc_shutdown_state: _RpcShutdownState | None = None
        self._draining_rpc_thread: threading.Thread | None = None
        self._draining_shutdown_state: _RpcShutdownState | None = None
        self._draining_pub_srv: Any = None

    def is_shutting_down(self) -> bool:
        state = getattr(self, "_draining_shutdown_state", None)
        if state is not None:
            if not state.done_event.is_set() or _pub_socket_still_open(state.pub_srv):
                return True
            self._draining_shutdown_state = None
            self._draining_rpc_thread = None
            self._draining_pub_srv = None
            return False
        thread = getattr(self, "_draining_rpc_thread", None)
        if thread is not None:
            if thread.is_alive():
                return True
            self._draining_rpc_thread = None
        pub_srv = getattr(self, "_draining_pub_srv", None)
        if pub_srv is not None:
            if _pub_socket_still_open(pub_srv):
                return True
            self._draining_pub_srv = None
        return False

    def get_conversation_message(self, message_id: str) -> dict[str, Any] | None:
        stores = self._stores
        if stores is None:
            return None
        store = stores.get("conversations")
        return store.conversation_message(message_id) if store is not None else None

    def update_conversation_message(self, message_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        from plugin.sdk.shared.contracts.conversations import message_from_event

        stores = self._stores
        if stores is None:
            return None
        store = stores.get("conversations")
        if store is None:
            return None
        event = store.patch_conversation(message_id, fields)
        if event is None:
            return None
        message = message_from_event(event)
        if self._on_record_accepted is not None:
            try:
                self._on_record_accepted(event)
            except Exception:
                logger.exception("message plane record observer failed")
        return message

    def _cleanup_embedded(
        self,
        *,
        rpc_srv=None,
        ingest_srv=None,
        pub_srv=None,
        ingest_thread: threading.Thread | None = None,
        rpc_thread: threading.Thread | None = None,
        rpc_shutdown_state: _RpcShutdownState | None = None,
    ) -> None:
        try:
            if rpc_srv is not None:
                rpc_srv.stop()
        except Exception:
            pass
        try:
            if ingest_srv is not None:
                ingest_srv.stop()
        except Exception:
            pass
        try:
            if ingest_srv is not None:
                ingest_srv.close()
        except Exception:
            pass
        try:
            if ingest_thread is not None and ingest_thread.is_alive():
                ingest_thread.join(timeout=1.0)
        except Exception:
            pass
        try:
            if rpc_thread is not None and rpc_thread.is_alive():
                rpc_thread.join(timeout=1.0)
        except Exception:
            pass

        rpc_still_alive = rpc_thread is not None and rpc_thread.is_alive()
        close_rpc_and_pub_here = True
        if rpc_still_alive:
            if rpc_shutdown_state is not None:
                with rpc_shutdown_state.lock:
                    if not rpc_shutdown_state.exited:
                        # Bounded join timed out while _run_rpc is still tearing down;
                        # leave rpc_srv and pub_srv for _run_rpc's finally block.
                        rpc_shutdown_state.defer_pub_close = True
                        close_rpc_and_pub_here = False
            else:
                close_rpc_and_pub_here = False

        if close_rpc_and_pub_here:
            try:
                if rpc_srv is not None:
                    rpc_srv.close()
            except Exception:
                pass
            try:
                if pub_srv is not None:
                    pub_srv.close()
            except Exception:
                pass
            if _pub_socket_still_open(pub_srv):
                self._draining_pub_srv = pub_srv
        else:
            self._draining_rpc_thread = rpc_thread
            self._draining_shutdown_state = rpc_shutdown_state
            if pub_srv is not None:
                self._draining_pub_srv = pub_srv

        self._rpc = None
        self._ingest = None
        self._pub = None
        self._stores = None
        self._thread = None
        self._ingest_thread = None
        self._rpc_shutdown_state = None

    def start(self) -> MessagePlaneEndpoints:
        return self._start_embedded()

    def _start_embedded(self) -> MessagePlaneEndpoints:
        if self._thread is not None and self._thread.is_alive():
            return self._endpoints
        if self.is_shutting_down():
            raise RuntimeError(
                "message_plane previous instance is still shutting down; retry start after it exits"
            )
        rpc_srv = None
        ingest_srv = None
        pub_srv = None
        ingest_thread = None
        t = None
        rpc_shutdown_state: _RpcShutdownState | None = None
        try:
            from plugin.message_plane.ingest_server import MessagePlaneIngestServer
            from plugin.message_plane.pub_server import MessagePlanePubServer
            from plugin.message_plane.rpc_server import MessagePlaneRpcServer
            from plugin.message_plane.stores import build_default_store_registry
            from plugin.settings import (
                MESSAGE_PLANE_FRAMES_STORE_MAXLEN,
                MESSAGE_PLANE_STORE_MAXLEN,
            )

            stores = build_default_store_registry(
                maxlen=MESSAGE_PLANE_STORE_MAXLEN,
                frames_maxlen=MESSAGE_PLANE_FRAMES_STORE_MAXLEN,
            )

            pub_srv = MessagePlanePubServer(endpoint=str(self._endpoints.pub))
            ingest_srv = MessagePlaneIngestServer(
                endpoint=str(self._endpoints.ingest),
                stores=stores,
                pub_server=pub_srv,
                auth_token=self._auth_token,
                on_record_accepted=self._on_record_accepted,
            )
            rpc_srv = MessagePlaneRpcServer(
                endpoint=str(self._endpoints.rpc),
                pub_server=pub_srv,
                stores=stores,
                auth_secret=self._rpc_auth_secret,
            )
            rpc_shutdown_state = _RpcShutdownState(pub_srv=pub_srv)

            ingest_thread = threading.Thread(target=ingest_srv.serve_forever, daemon=True, name="message-plane-ingest")
            ingest_thread.start()

            def _run_rpc() -> None:
                try:
                    rpc_srv.serve_forever()
                finally:
                    try:
                        try:
                            rpc_srv.close()
                        except Exception:
                            pass
                        if rpc_shutdown_state is not None:
                            should_close_pub = False
                            with rpc_shutdown_state.lock:
                                rpc_shutdown_state.exited = True
                                should_close_pub = rpc_shutdown_state.defer_pub_close
                            if should_close_pub and rpc_shutdown_state.pub_srv is not None:
                                try:
                                    rpc_shutdown_state.pub_srv.close()
                                except Exception:
                                    pass
                    finally:
                        if rpc_shutdown_state is not None:
                            rpc_shutdown_state.done_event.set()

            t = threading.Thread(target=_run_rpc, daemon=True, name="message-plane-rpc")
            t.start()

            self._thread = t
            self._ingest_thread = ingest_thread
            self._rpc = rpc_srv
            self._stores = stores
            self._ingest = ingest_srv
            self._pub = pub_srv
            self._rpc_shutdown_state = rpc_shutdown_state
            logger.info("message_plane embedded started")
        except Exception as e:
            logger.warning("message_plane embedded start failed: {}", e)
            self._cleanup_embedded(
                rpc_srv=rpc_srv,
                ingest_srv=ingest_srv,
                pub_srv=pub_srv,
                ingest_thread=ingest_thread,
                rpc_thread=t,
                rpc_shutdown_state=rpc_shutdown_state,
            )
            raise
        return self._endpoints

    def is_alive(self) -> bool:
        """True only while BOTH serving threads are still running.

        Not "either": the RPC thread answers health probes and the ingest thread
        accepts records, so a plane with only one left is not usable. And the
        asymmetry is not harmless -- ``health_check`` reaches the RPC endpoint
        only, so an ingest thread that exited while RPC kept serving would probe
        healthy, and an ``either`` answer here would agree with it. The plane
        would take no records while the delivery path latched as ready.
        """
        return all(
            t is not None and t.is_alive()
            for t in (self._thread, self._ingest_thread)
        )

    def stop(self) -> None:
        rpc_srv = self._rpc
        ingest_srv = self._ingest
        pub_srv = self._pub
        ingest_thread = self._ingest_thread
        rpc_thread = self._thread
        rpc_shutdown_state = getattr(self, "_rpc_shutdown_state", None)

        if (
            rpc_srv is None
            and ingest_srv is None
            and pub_srv is None
            and ingest_thread is None
            and rpc_thread is None
            and rpc_shutdown_state is None
        ):
            return

        self._rpc = None
        self._ingest = None
        self._pub = None
        self._stores = None
        self._thread = None
        self._ingest_thread = None
        self._rpc_shutdown_state = None

        self._cleanup_embedded(
            rpc_srv=rpc_srv,
            ingest_srv=ingest_srv,
            pub_srv=pub_srv,
            ingest_thread=ingest_thread,
            rpc_thread=rpc_thread,
            rpc_shutdown_state=rpc_shutdown_state,
        )

    def health_check(self, *, timeout_s: float = 1.0) -> bool:
        if not _wait_tcp_ready(str(self._endpoints.rpc), timeout_s=float(timeout_s)):
            return False
        token = mint_rpc_token("server", secret=self._rpc_auth_secret) if self._rpc_auth_secret else None
        return _rpc_health_check(
            str(self._endpoints.rpc),
            timeout_s=float(timeout_s),
            auth_token=token,
        )

    async def health_check_async(self, *, timeout_s: float = 1.0) -> bool:
        # Async-safe variant of ``health_check`` — never blocks the event loop thread.
        if not await _wait_tcp_ready_async(str(self._endpoints.rpc), timeout_s=float(timeout_s)):
            return False
        token = mint_rpc_token("server", secret=self._rpc_auth_secret) if self._rpc_auth_secret else None
        return await asyncio.to_thread(
            _rpc_health_check,
            str(self._endpoints.rpc),
            timeout_s=float(timeout_s),
            auth_token=token,
        )


def _parse_tcp_endpoint(endpoint: str) -> tuple[str, int] | None:
    if not isinstance(endpoint, str) or not endpoint.startswith("tcp://"):
        return None
    host_port = endpoint[6:]
    if ":" not in host_port:
        return None
    host, port_text = host_port.rsplit(":", 1)
    if not host:
        return None
    try:
        port = int(port_text)
    except (TypeError, ValueError):
        return None
    if port <= 0 or port > 65535:
        return None
    return host, port


def _is_tcp_port_available(host: str, port: int) -> bool:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        try:
            probe.close()
        except OSError:
            pass


def _resolve_endpoint_with_fallback(endpoint: str, used_ports: set[tuple[str, int]]) -> str:
    parsed = _parse_tcp_endpoint(endpoint)
    if parsed is None:
        return endpoint
    host, base_port = parsed

    if (host, base_port) not in used_ports and _is_tcp_port_available(host, base_port):
        used_ports.add((host, base_port))
        return endpoint

    for port in range(base_port + 1, base_port + 200):
        hp = (host, port)
        if hp in used_ports:
            continue
        if _is_tcp_port_available(host, port):
            used_ports.add(hp)
            fallback = f"tcp://{host}:{port}"
            logger.warning("message_plane endpoint occupied, fallback: {} -> {}", endpoint, fallback)
            return fallback

    return endpoint


def build_message_plane_runner(
    *,
    auth_token: str,
    on_record_accepted: Callable[[dict[str, Any]], None] | None = None,
    rpc_auth_secret: str | None = None,
) -> MessagePlaneRunner:
    from plugin.settings import (
        MESSAGE_PLANE_ZMQ_INGEST_ENDPOINT,
        MESSAGE_PLANE_ZMQ_PUB_ENDPOINT,
        MESSAGE_PLANE_ZMQ_RPC_ENDPOINT,
    )

    rpc_env = os.getenv("NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT", str(MESSAGE_PLANE_ZMQ_RPC_ENDPOINT))
    pub_env = os.getenv("NEKO_MESSAGE_PLANE_ZMQ_PUB_ENDPOINT", str(MESSAGE_PLANE_ZMQ_PUB_ENDPOINT))
    ingest_env = os.getenv("NEKO_MESSAGE_PLANE_ZMQ_INGEST_ENDPOINT", str(MESSAGE_PLANE_ZMQ_INGEST_ENDPOINT))

    used_ports: set[tuple[str, int]] = set()
    rpc_ep = _resolve_endpoint_with_fallback(str(rpc_env), used_ports)
    pub_ep = _resolve_endpoint_with_fallback(str(pub_env), used_ports)
    ingest_ep = _resolve_endpoint_with_fallback(str(ingest_env), used_ports)

    os.environ["NEKO_MESSAGE_PLANE_ZMQ_RPC_ENDPOINT"] = rpc_ep
    os.environ["NEKO_MESSAGE_PLANE_ZMQ_PUB_ENDPOINT"] = pub_ep
    os.environ["NEKO_MESSAGE_PLANE_ZMQ_INGEST_ENDPOINT"] = ingest_ep

    endpoints = MessagePlaneEndpoints(
        rpc=rpc_ep,
        pub=pub_ep,
        ingest=ingest_ep,
    )

    return PythonMessagePlaneRunner(
        endpoints=endpoints,
        auth_token=auth_token,
        on_record_accepted=on_record_accepted,
        rpc_auth_secret=rpc_auth_secret,
    )
