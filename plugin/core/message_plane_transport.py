from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import itertools
import threading
import time
import uuid
import weakref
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


@dataclass
class _AsyncLoopState:
    loop_ref: weakref.ref[asyncio.AbstractEventLoop]
    sock: Optional[Any] = None
    ctx: Optional[Any] = None
    send_lock: Optional[asyncio.Lock] = None
    pending: Dict[str, asyncio.Future[Optional[Dict[str, Any]]]] = field(default_factory=dict)
    recv_task: Optional[asyncio.Task[None]] = None
    closed: bool = False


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
            self._tls = threading.local()
            self._lock = threading.Lock()  # Protect socket creation
        except Exception:
            self._tls = None
            self._lock = None

        self._req_seq_iter = itertools.count(1)
        # Isolate async sockets, send locks, waiters, and recv tasks strictly per event loop.
        self._async_states: Dict[int, _AsyncLoopState] = {}
        self._async_states_lock = threading.Lock()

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
        seq_iter = getattr(self, "_req_seq_iter", None)
        if seq_iter is not None:
            return f"{self._plugin_id}:{next(seq_iter)}"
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

    @staticmethod
    def _dispose_loop_state_handles(state: _AsyncLoopState) -> None:
        sock = state.sock
        ctx = state.ctx
        state.sock = None
        state.ctx = None
        if sock is not None:
            try:
                sock.close(linger=0)
            except Exception:
                pass
        if ctx is not None:
            try:
                ctx.term()
            except Exception:
                pass

    @classmethod
    def _dispose_loop_state_in_owner(cls, state: _AsyncLoopState) -> None:
        state.closed = True
        for waiter in list(state.pending.values()):
            if not waiter.done():
                waiter.set_result(None)
        state.pending.clear()
        task = state.recv_task
        state.recv_task = None
        if task is not None and not task.done():
            try:
                task.cancel()
            except Exception:
                pass
        cls._dispose_loop_state_handles(state)

    def _get_loop_state(self, loop: asyncio.AbstractEventLoop) -> _AsyncLoopState:
        dead_states: List[_AsyncLoopState] = []
        key = id(loop)
        with self._async_states_lock:
            for existing_key in list(self._async_states.keys()):
                entry = self._async_states[existing_key]
                owner = entry.loop_ref()
                if owner is None or owner.is_closed() or (existing_key == key and owner is not loop):
                    dead_states.append(self._async_states.pop(existing_key))
            state = self._async_states.get(key)
            if state is None:
                state = _AsyncLoopState(
                    loop_ref=weakref.ref(loop),
                    send_lock=asyncio.Lock(),
                )
                self._async_states[key] = state
            elif state.send_lock is None:
                state.send_lock = asyncio.Lock()
        for dead in dead_states:
            dead.closed = True
            self._dispose_loop_state_handles(dead)
        return state

    def close(self) -> None:
        """Close thread-local sync sockets and all per-loop async RPC resources."""
        if getattr(self, "_tls", None) is not None:
            for attr, closer in (("sock", "close"), ("ctx", "term")):
                target = getattr(self._tls, attr, None)
                if target is not None:
                    try:
                        if closer == "close":
                            target.close(linger=0)
                        else:
                            target.term()
                    except Exception:
                        pass
                    try:
                        setattr(self._tls, attr, None)
                    except Exception:
                        pass
        states_lock = getattr(self, "_async_states_lock", None)
        async_states = getattr(self, "_async_states", None)
        if states_lock is None or async_states is None:
            return
        with states_lock:
            states = list(async_states.values())
            async_states.clear()
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        for state in states:
            owner = state.loop_ref()
            if owner is cur_loop and owner is not None and not owner.is_closed():
                self._dispose_loop_state_in_owner(state)
            elif owner is not None and owner.is_running():
                try:
                    owner.call_soon_threadsafe(self._dispose_loop_state_in_owner, state)
                except Exception:
                    state.closed = True
                    self._dispose_loop_state_handles(state)
            else:
                state.closed = True
                self._dispose_loop_state_handles(state)

    async def _get_async_sock(self):
        """Get asynchronous ZMQ socket bound strictly to the current event loop."""
        loop = asyncio.get_running_loop()
        state = self._get_loop_state(loop)
        if state.sock is not None:
            return state.sock

        try:
            import zmq.asyncio
        except Exception:
            return None

        ctx = zmq.asyncio.Context()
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
        state.ctx = ctx
        state.sock = sock
        return sock

    def _ensure_async_recv_task(
        self,
        state: _AsyncLoopState,
        sock: Any,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        task = state.recv_task
        if task is None or task.done():
            state.recv_task = loop.create_task(self._async_recv_loop(state, sock, loop))

    def _cancel_async_recv_task_if_idle(
        self,
        state: _AsyncLoopState,
    ) -> Optional[asyncio.Task[None]]:
        if state.pending:
            return None
        task = state.recv_task
        if task is None or task.done():
            state.recv_task = None
            return None
        state.recv_task = None
        task.cancel()
        return task

    async def _async_recv_loop(
        self,
        state: _AsyncLoopState,
        sock: Any,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        try:
            while state.pending and not state.closed:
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
                    waiter = state.pending.pop(_req_id, None)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(resp)
        except asyncio.CancelledError:
            raise
        except Exception:
            pending = list(state.pending.values())
            state.pending.clear()
            for waiter in pending:
                if not waiter.done():
                    waiter.set_result(None)
        finally:
            if state.recv_task is asyncio.current_task():
                state.recv_task = None
            if state.pending and not state.closed:
                try:
                    cur_loop = asyncio.get_running_loop()
                    if (
                        (state.recv_task is None or state.recv_task.done())
                        and cur_loop is loop
                        and state.loop_ref() is loop
                        and (state.sock is None or state.sock is sock)
                    ):
                        state.recv_task = cur_loop.create_task(
                            self._async_recv_loop(state, sock, loop)
                        )
                except Exception:
                    pass

    async def request_async(self, *, op: str, args: Dict[str, Any], timeout: float) -> Optional[Dict[str, Any]]:
        """Asynchronous RPC request demultiplexed by ``req_id``."""
        try:
            import zmq.asyncio  # noqa: F401
        except Exception:
            return None

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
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

        state = self._get_loop_state(loop)
        send_lock = state.send_lock
        if send_lock is None:
            send_lock = asyncio.Lock()
            state.send_lock = send_lock
        waiter: asyncio.Future[Optional[Dict[str, Any]]] = loop.create_future()
        cancelled = False
        lock_acquired = False
        try:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            await asyncio.wait_for(send_lock.acquire(), timeout=remaining)
            lock_acquired = True
            try:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return None
                # Register waiter only once ready to send so recv loop never polls for unsent requests.
                state.pending[req_id] = waiter
                await asyncio.wait_for(
                    sock.send(raw, flags=0, copy=False, track=False),
                    timeout=remaining,
                )
                self._ensure_async_recv_task(state, sock, loop)
            finally:
                if lock_acquired:
                    send_lock.release()
                    lock_acquired = False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            return await asyncio.wait_for(waiter, timeout=remaining)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except (asyncio.TimeoutError, Exception):
            return None
        finally:
            if lock_acquired:
                send_lock.release()
            state.pending.pop(req_id, None)
            task = self._cancel_async_recv_task_if_idle(state)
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
            timeout: End-to-end timeout covering send lock, sends, and replies

        Returns:
            List of responses (None for failed requests)
        """
        try:
            import zmq.asyncio  # noqa: F401
        except Exception:
            return [None] * len(requests)

        if not requests:
            return []

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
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

        state = self._get_loop_state(loop)
        send_lock = state.send_lock
        if send_lock is None:
            send_lock = asyncio.Lock()
            state.send_lock = send_lock
        futures: Dict[int, tuple[str, asyncio.Future[Optional[Dict[str, Any]]]]] = {}
        for idx, req_id, _raw in prepared:
            fut: asyncio.Future[Optional[Dict[str, Any]]] = loop.create_future()
            futures[idx] = (req_id, fut)

        cancelled = False
        lock_acquired = False
        sent_waiters: List[asyncio.Future[Optional[Dict[str, Any]]]] = []
        try:
            remaining = deadline - loop.time()
            if remaining > 0:
                try:
                    await asyncio.wait_for(send_lock.acquire(), timeout=remaining)
                    lock_acquired = True
                except asyncio.TimeoutError:
                    lock_acquired = False
            if lock_acquired:
                try:
                    for idx, req_id, raw in prepared:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            break
                        state.pending[req_id] = futures[idx][1]
                        try:
                            await asyncio.wait_for(
                                sock.send(raw, flags=0, copy=False, track=False),
                                timeout=remaining,
                            )
                            self._ensure_async_recv_task(state, sock, loop)
                            sent_waiters.append(futures[idx][1])
                        except asyncio.TimeoutError:
                            state.pending.pop(req_id, None)
                            break
                        except Exception:
                            state.pending.pop(req_id, None)
                finally:
                    if lock_acquired:
                        send_lock.release()
                        lock_acquired = False

            if sent_waiters:
                remaining = deadline - loop.time()
                if remaining > 0:
                    await asyncio.wait(sent_waiters, timeout=remaining)
                else:
                    # Yield once so already-arrived responses queued by recv loop settle before reading.
                    await asyncio.sleep(0)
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
            if lock_acquired:
                send_lock.release()
            for _req_id, _fut in futures.values():
                state.pending.pop(_req_id, None)
            task = self._cancel_async_recv_task_if_idle(state)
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
