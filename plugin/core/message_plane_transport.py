from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Dict, List, Optional, Union, Coroutine, cast

import ormsgpack

try:
    import zmq
except Exception:  # pragma: no cover
    zmq = None

try:
    import zmq.asyncio
except Exception:  # pragma: no cover
    pass


class MessagePlaneRpcClient:
    def __init__(
        self,
        *,
        plugin_id: str,
        endpoint: str,
        auth_token: Optional[str] = None,
    ) -> None:
        if zmq is None:
            raise RuntimeError("pyzmq is not available")
        self._plugin_id = str(plugin_id)
        self._endpoint = str(endpoint)
        self._auth_token = str(auth_token) if auth_token else ""
        try:
            import threading

            self._tls = threading.local()
            self._lock = threading.Lock()  # Protect socket creation
        except Exception:
            self._tls = None
            self._lock = None
        
        # Async socket cache (bound to the running event loop)
        self._async_sock_cache: Optional[Any] = None
        self._async_ctx_cache: Optional[Any] = None
        self._async_loop: Optional[asyncio.AbstractEventLoop] = None
        self._async_send_lock: Optional[asyncio.Lock] = None
        self._async_send_lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._async_pending: Dict[str, asyncio.Future[Optional[Dict[str, Any]]]] = {}
        self._async_recv_task: Optional[asyncio.Task[None]] = None

    def _get_sock(self):
        if self._tls is not None:
            sock = getattr(self._tls, "sock", None)
            if sock is not None:
                return sock
        if zmq is None:
            return None
        
        # Protect socket creation with lock to avoid ZMQ assertion failures
        if self._lock is not None:
            with self._lock:
                # Double-check after acquiring lock
                if self._tls is not None:
                    sock = getattr(self._tls, "sock", None)
                    if sock is not None:
                        return sock
                
                # Use thread-local context to avoid context lock contention
                if self._tls is not None:
                    ctx = getattr(self._tls, "ctx", None)
                    if ctx is None:
                        ctx = zmq.Context()
                        self._tls.ctx = ctx
                else:
                    ctx = zmq.Context.instance()
                
                sock = ctx.socket(zmq.DEALER)
                # Executor threads may connect in the same millisecond. A
                # ROUTER must see a distinct identity for each DEALER socket.
                ident = f"mp:{self._plugin_id}:{uuid.uuid4().hex}".encode("utf-8")
                try:
                    sock.setsockopt(zmq.IDENTITY, ident)
                except Exception:
                    pass
                try:
                    sock.setsockopt(zmq.LINGER, 0)
                except Exception:
                    pass
                try:
                    # TCP_NODELAY for lower latency
                    sock.setsockopt(getattr(zmq, 'TCP_NODELAY', 1), 1)
                except Exception:
                    pass
                try:
                    # Increase buffer sizes for better throughput
                    sock.setsockopt(zmq.RCVBUF, 2*1024*1024)  # 2MB receive buffer
                except Exception:
                    pass
                try:
                    sock.setsockopt(zmq.SNDBUF, 2*1024*1024)  # 2MB send buffer
                except Exception:
                    pass
                try:
                    # Increase high water mark for better burst performance
                    sock.setsockopt(zmq.RCVHWM, 10000)
                except Exception:
                    pass
                try:
                    sock.setsockopt(zmq.SNDHWM, 10000)
                except Exception:
                    pass
                sock.connect(self._endpoint)
                if self._tls is not None:
                    try:
                        self._tls.sock = sock
                    except Exception:
                        pass
                return sock
        else:
            # No threading support, use global context
            ctx = zmq.Context.instance()
            sock = ctx.socket(zmq.DEALER)
            ident = f"mp:{self._plugin_id}:{int(time.time() * 1000)}".encode("utf-8")
            try:
                sock.setsockopt(zmq.IDENTITY, ident)
            except Exception:
                pass
            try:
                sock.setsockopt(zmq.LINGER, 0)
            except Exception:
                pass
            sock.connect(self._endpoint)
            return sock

    def _next_req_id(self) -> str:
        if self._tls is not None:
            try:
                n = int(getattr(self._tls, "req_seq", 0) or 0) + 1
                self._tls.req_seq = n
                return f"{self._plugin_id}:{n}"
            except Exception:
                pass
        return str(uuid.uuid4())
    
    def _is_in_event_loop(self) -> bool:
        """Detect whether currently running inside an event loop."""
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _get_async_send_lock(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        if self._async_send_lock is None or self._async_send_lock_loop is not loop:
            self._async_send_lock = asyncio.Lock()
            self._async_send_lock_loop = loop
        return self._async_send_lock

    async def _get_async_sock(self):
        """Get asynchronous ZMQ socket, reusing connections per event loop."""
        loop = asyncio.get_running_loop()
        if self._async_sock_cache is not None and self._async_loop is loop:
            self._get_async_send_lock(loop)
            return self._async_sock_cache

        old_sock = self._async_sock_cache
        old_ctx = self._async_ctx_cache
        old_task = self._async_recv_task
        self._async_sock_cache = None
        self._async_ctx_cache = None
        self._async_recv_task = None
        self._async_loop = None
        self._async_send_lock = None
        self._async_send_lock_loop = None
        for waiter in list(self._async_pending.values()):
            if not waiter.done():
                waiter.set_result(None)
        self._async_pending.clear()
        if old_task is not None and not old_task.done():
            try:
                old_task.cancel()
            except Exception:
                pass
        if old_sock is not None:
            try:
                old_sock.close(linger=0)
            except Exception:
                pass
        if old_ctx is not None:
            try:
                old_ctx.term()
            except Exception:
                pass

        try:
            import zmq.asyncio
        except Exception:
            return None

        if self._async_ctx_cache is None:
            self._async_ctx_cache = zmq.asyncio.Context()

        ctx = self._async_ctx_cache
        sock = ctx.socket(zmq.DEALER)
        ident = f"mp:{self._plugin_id}:{uuid.uuid4().hex}".encode("utf-8")

        try:
            sock.setsockopt(zmq.IDENTITY, ident)
        except Exception:
            pass
        try:
            sock.setsockopt(zmq.LINGER, 0)
        except Exception:
            pass
        try:
            sock.setsockopt(getattr(zmq, 'TCP_NODELAY', 1), 1)
        except Exception:
            pass
        try:
            sock.setsockopt(zmq.RCVBUF, 2*1024*1024)
        except Exception:
            pass
        try:
            sock.setsockopt(zmq.SNDBUF, 2*1024*1024)
        except Exception:
            pass
        try:
            sock.setsockopt(zmq.RCVHWM, 10000)
        except Exception:
            pass
        try:
            sock.setsockopt(zmq.SNDHWM, 10000)
        except Exception:
            pass

        sock.connect(self._endpoint)
        self._async_sock_cache = sock
        self._async_loop = loop
        self._get_async_send_lock(loop)
        return sock

    def _ensure_async_recv_task(self, sock: Any, loop: asyncio.AbstractEventLoop) -> None:
        task = self._async_recv_task
        if task is None or task.done():
            self._async_recv_task = loop.create_task(self._async_recv_loop(sock))

    def _cancel_async_recv_task_if_idle(self) -> Optional[asyncio.Task[None]]:
        if self._async_pending:
            return None
        task = self._async_recv_task
        if task is None or task.done():
            self._async_recv_task = None
            return None
        self._async_recv_task = None
        task.cancel()
        return task

    async def _async_recv_loop(self, sock: Any) -> None:
        try:
            while self._async_pending:
                resp_frame = await sock.recv(flags=0, copy=False)
                resp_raw = bytes(resp_frame)
                try:
                    resp = ormsgpack.unpackb(resp_raw)
                except Exception:
                    continue
                if not isinstance(resp, dict):
                    continue
                _req_id = resp.get("req_id")
                _v = resp.get("v")
                _ok = resp.get("ok")
                if isinstance(_req_id, str) and _v == 1 and isinstance(_ok, bool):
                    waiter = self._async_pending.pop(_req_id, None)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(resp)
        except asyncio.CancelledError:
            raise
        except Exception:
            pending = list(self._async_pending.values())
            self._async_pending.clear()
            for waiter in pending:
                if not waiter.done():
                    waiter.set_result(None)
        finally:
            if self._async_recv_task is asyncio.current_task():
                self._async_recv_task = None
            if self._async_pending:
                try:
                    cur_loop = asyncio.get_running_loop()
                    if self._async_sock_cache is sock and self._async_loop is cur_loop:
                        self._async_recv_task = cur_loop.create_task(self._async_recv_loop(sock))
                except Exception:
                    pass

    async def request_async(self, *, op: str, args: Dict[str, Any], timeout: float) -> Optional[Dict[str, Any]]:
        """Asynchronous RPC request demultiplexed by ``req_id``."""
        try:
            import zmq.asyncio  # noqa: F401
        except Exception:
            return None

        sock = await self._get_async_sock()
        if sock is None:
            return None

        req_id = self._next_req_id()
        req = {
            "v": 1,
            "op": op,
            "req_id": req_id,
            "args": args,
            "from_plugin": self._plugin_id
        }
        if self._auth_token:
            req["_auth"] = self._auth_token

        try:
            # Zero-copy optimization: serialize directly to bytes, avoiding intermediate copies.
            raw = ormsgpack.packb(req)
        except Exception:
            return None

        loop = asyncio.get_running_loop()
        send_lock = self._get_async_send_lock(loop)
        waiter: asyncio.Future[Optional[Dict[str, Any]]] = loop.create_future()
        self._async_pending[req_id] = waiter
        cancelled = False
        try:
            async with send_lock:
                # Register waiter before sending so a fast reply is never lost.
                self._ensure_async_recv_task(sock, loop)
                await sock.send(raw, flags=0, copy=False, track=False)
            return await asyncio.wait_for(waiter, timeout=timeout)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except asyncio.TimeoutError:
            return None
        except Exception:
            return None
        finally:
            self._async_pending.pop(req_id, None)
            task = self._cancel_async_recv_task_if_idle()
            if not cancelled and task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
    
    def request_sync(self, *, op: str, args: Dict[str, Any], timeout: float) -> Optional[Dict[str, Any]]:
        """Synchronous RPC request (original request method)."""
        if zmq is None:
            return None
        sock = self._get_sock()
        if sock is None:
            return None
        req_id = self._next_req_id()
        # Fast path: pre-allocate dict with exact size to avoid rehashing
        req = {
            "v": 1,
            "op": op,
            "req_id": req_id,
            "args": args,
            "from_plugin": self._plugin_id
        }
        if self._auth_token:
            req["_auth"] = self._auth_token
        try:
            # Zero-copy optimization: serialize directly.
            raw = ormsgpack.packb(req)
        except Exception:
            return None
        try:
            # Zero-copy send: copy=False avoids internal ZMQ copies; track=False avoids tracking overhead.
            sock.send(raw, flags=0, copy=False, track=False)
        except Exception:
            return None
        deadline = time.time() + timeout
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return None
            try:
                events = sock.poll(timeout=int(remaining * 1000), flags=zmq.POLLIN)
                if events == 0:
                    continue
            except Exception:
                return None
            try:
                # Zero-copy receive: copy=False returns Frame, requiring bytes conversion.
                resp_frame = sock.recv(flags=0, copy=False)
                resp_raw = bytes(resp_frame)  # Frame to bytes
            except Exception:
                return None
            try:
                # Deserialize directly.
                resp = ormsgpack.unpackb(resp_raw)
            except Exception:
                continue
            if isinstance(resp, dict):
                _req_id = resp.get("req_id")
                _v = resp.get("v")
                _ok = resp.get("ok")
                if _req_id == req_id and _v == 1 and isinstance(_ok, bool):
                    return resp
    
    def request(self, *, op: str, args: Dict[str, Any], timeout: float) -> Union[Optional[Dict[str, Any]], Coroutine[Any, Any, Optional[Dict[str, Any]]]]:
        """Smart RPC: detect execution environment and choose sync/async execution.
        
        Returns:
            Coroutine in an event loop; result dictionary otherwise
        """
        if self._is_in_event_loop():
            return self.request_async(op=op, args=args, timeout=timeout)
        return self.request_sync(op=op, args=args, timeout=timeout)
    
    async def batch_request_async(self, requests: List[Dict[str, Any]], *, timeout: float = 5.0) -> List[Optional[Dict[str, Any]]]:
        """Asynchronous batch requests demultiplexed by ``req_id``.

        Args:
            requests: List of ``{"op": str, "args": dict}`` requests
            timeout: Timeout for all requests

        Returns:
            List of responses (None for failed requests)
        """
        try:
            import zmq.asyncio  # noqa: F401
        except Exception:
            return [None] * len(requests)

        if not requests:
            return []

        sock = await self._get_async_sock()
        if sock is None:
            return [None] * len(requests)

        prepared: List[tuple[int, str, bytes]] = []
        for i, req_data in enumerate(requests):
            req_id = self._next_req_id()
            req = {
                "v": 1,
                "op": req_data.get("op", ""),
                "req_id": req_id,
                "args": req_data.get("args", {}),
                "from_plugin": self._plugin_id,
            }
            if self._auth_token:
                req["_auth"] = self._auth_token

            try:
                raw = ormsgpack.packb(req)
            except Exception:
                continue
            prepared.append((i, req_id, raw))

        responses: List[Optional[Dict[str, Any]]] = cast(List[Optional[Dict[str, Any]]], [None] * len(requests))
        if not prepared:
            return responses

        loop = asyncio.get_running_loop()
        send_lock = self._get_async_send_lock(loop)
        futures: Dict[int, tuple[str, asyncio.Future[Optional[Dict[str, Any]]]]] = {}
        for idx, req_id, _raw in prepared:
            fut: asyncio.Future[Optional[Dict[str, Any]]] = loop.create_future()
            futures[idx] = (req_id, fut)
            self._async_pending[req_id] = fut

        cancelled = False
        try:
            sent_waiters: List[asyncio.Future[Optional[Dict[str, Any]]]] = []
            async with send_lock:
                self._ensure_async_recv_task(sock, loop)
                for idx, req_id, raw in prepared:
                    try:
                        await sock.send(raw, flags=0, copy=False, track=False)
                        sent_waiters.append(futures[idx][1])
                    except Exception:
                        self._async_pending.pop(req_id, None)
            if sent_waiters:
                await asyncio.wait(sent_waiters, timeout=timeout)
            for idx, (_req_id, fut) in futures.items():
                if fut.done() and not fut.cancelled():
                    res = fut.result()
                    if isinstance(res, dict):
                        responses[idx] = res
            return responses
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception:
            return responses
        finally:
            for _req_id, _fut in futures.values():
                self._async_pending.pop(_req_id, None)
            task = self._cancel_async_recv_task_if_idle()
            if not cancelled and task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass


def format_rpc_error(err: Any) -> str:
    if err is None:
        return "message_plane error"
    if isinstance(err, str):
        return err
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("message")
        if isinstance(code, str) and isinstance(msg, str):
            return f"{code}: {msg}" if code else msg
        if isinstance(msg, str):
            return msg
    try:
        return str(err)
    except Exception:
        return "message_plane error"
