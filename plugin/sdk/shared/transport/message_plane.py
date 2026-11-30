"""Shared facade for message-plane transport."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import inspect as _inspect
import itertools
import threading
import time
import uuid
import weakref
from collections import defaultdict
from typing import Any, Awaitable, Protocol, cast

try:
    import ormsgpack
except Exception:  # pragma: no cover
    ormsgpack = None  # type: ignore

try:
    import zmq
except Exception:  # pragma: no cover
    zmq = None  # type: ignore

from plugin.sdk.shared.core.types import JsonObject, JsonValue, PluginContextProtocol
from plugin.sdk.shared.models import Err, Ok, Result
from plugin.sdk.shared.models.exceptions import CapabilityUnavailableError, InvalidArgumentError, SdkError, TransportError

MessagePlaneFacadeError = InvalidArgumentError | TransportError


class MessageHandler(Protocol):
    def __call__(self, payload: JsonObject) -> Awaitable[Result[None, SdkError]]: ...


class _SockLike(Protocol):
    def send(self, data: bytes, **kwargs: Any) -> Any: ...
    def recv(self, **kwargs: Any) -> Any: ...
    def poll(self, timeout: int, flags: int) -> Any: ...


class MessagePlaneTransport:
    """Async-first message-plane facade."""

    def __init__(self, *, plugin_ctx: PluginContextProtocol | None = None):
        self.plugin_ctx = plugin_ctx
        self._handlers: dict[str, list[MessageHandler]] = defaultdict(list)

    @staticmethod
    def _validate_topic(topic: str) -> Result[None, InvalidArgumentError]:
        if not isinstance(topic, str) or topic.strip() == "":
            return Err(InvalidArgumentError("topic must be non-empty"))
        return _OK_NONE

    @staticmethod
    def _validate_timeout(timeout: float) -> Result[None, InvalidArgumentError]:
        if timeout <= 0:
            return Err(InvalidArgumentError("timeout must be > 0"))
        return _OK_NONE

    @staticmethod
    def _normalize_error(error: Exception, *, op_name: str, topic: str | None = None, timeout: float | None = None) -> SdkError:
        return error if isinstance(error, SdkError) else TransportError(str(error), op_name=op_name, topic=topic, timeout=timeout)

    async def _publish(self, topic: str, payload: JsonObject, *, timeout: float, op_name: str) -> Result[None, MessagePlaneFacadeError]:
        try:
            if self.plugin_ctx is not None:
                push = getattr(self.plugin_ctx, "push_message", None)
                if callable(push):
                    push_result = push(
                        source="message_plane",
                        message_type="notify",
                        description=topic,
                        metadata={"payload": payload, "topic": topic},
                    )
                    if _inspect.isawaitable(push_result):
                        push_result = await push_result
                    if (
                        isinstance(push_result, dict)
                        and push_result.get("submitted") is False
                    ):
                        raw_reason = push_result.get("reason")
                        reason = (
                            raw_reason
                            if isinstance(raw_reason, str)
                            and raw_reason in {
                                "backpressure",
                                "transport_error",
                                "transport_unavailable",
                            }
                            else "transport_error"
                        )
                        return Err(
                            TransportError(
                                "local message submission was rejected",
                                code="message_submission_failed",
                                op_name=op_name,
                                topic=topic,
                                timeout=timeout,
                                reason=reason,
                            )
                        )
            for handler in list(self._handlers.get(topic, [])):
                _raw = handler(payload)
                result = (await _raw) if _inspect.isawaitable(_raw) else _raw
                if isinstance(result, Err):
                    error = result.error if isinstance(result.error, Exception) else TransportError(str(result.error), op_name=op_name, topic=topic, timeout=timeout)
                    return Err(self._normalize_error(error, op_name=op_name, topic=topic, timeout=timeout))
            return Ok(None)
        except Exception as error:
            return Err(self._normalize_error(error, op_name=op_name, topic=topic, timeout=timeout))

    async def request(self, topic: str, payload: JsonObject, *, timeout: float = 10.0) -> Result[JsonObject | JsonValue | None, MessagePlaneFacadeError]:
        topic_ok = self._validate_topic(topic)
        if isinstance(topic_ok, Err):
            return cast(Result[JsonObject | JsonValue | None, MessagePlaneFacadeError], topic_ok)
        timeout_ok = self._validate_timeout(timeout)
        if isinstance(timeout_ok, Err):
            return cast(Result[JsonObject | JsonValue | None, MessagePlaneFacadeError], timeout_ok)
        try:
            requester = getattr(self.plugin_ctx, "message_plane_request", None) if self.plugin_ctx is not None else None
            if callable(requester):
                result = await requester(topic=topic, payload=payload, timeout=timeout)
                if isinstance(result, (dict, list, str, int, float, bool)) or result is None:
                    return Ok(result)
                return Ok({"result": result})
            return Err(
                CapabilityUnavailableError(
                    "message-plane request is not available on plugin_ctx",
                    op_name="message_plane.request",
                    capability="plugin_ctx.message_plane_request",
                    topic=topic,
                    timeout=timeout,
                )
            )
        except Exception as error:
            return cast(Result[JsonObject | JsonValue | None, MessagePlaneFacadeError], Err(error if isinstance(error, SdkError) else TransportError(str(error), op_name="message_plane.request", topic=topic, timeout=timeout)))

    async def notify(self, topic: str, payload: JsonObject, *, timeout: float = 5.0) -> Result[None, MessagePlaneFacadeError]:
        topic_ok = self._validate_topic(topic)
        if isinstance(topic_ok, Err):
            return cast(Result[None, MessagePlaneFacadeError], topic_ok)
        timeout_ok = self._validate_timeout(timeout)
        if isinstance(timeout_ok, Err):
            return cast(Result[None, MessagePlaneFacadeError], timeout_ok)
        try:
            return cast(Result[None, MessagePlaneFacadeError], await self._publish(topic, payload, timeout=timeout, op_name="message_plane.notify"))
        except Exception as error:
            return cast(Result[None, MessagePlaneFacadeError], Err(error if isinstance(error, SdkError) else TransportError(str(error), op_name="message_plane.notify", topic=topic, timeout=timeout)))

    async def publish(self, topic: str, payload: JsonObject, *, timeout: float = 5.0) -> Result[None, MessagePlaneFacadeError]:
        topic_ok = self._validate_topic(topic)
        if isinstance(topic_ok, Err):
            return cast(Result[None, MessagePlaneFacadeError], topic_ok)
        timeout_ok = self._validate_timeout(timeout)
        if isinstance(timeout_ok, Err):
            return cast(Result[None, MessagePlaneFacadeError], timeout_ok)
        try:
            return cast(Result[None, MessagePlaneFacadeError], await self._publish(topic, payload, timeout=timeout, op_name="message_plane.publish"))
        except Exception as error:
            return cast(Result[None, MessagePlaneFacadeError], Err(error if isinstance(error, SdkError) else TransportError(str(error), op_name="message_plane.publish", topic=topic, timeout=timeout)))

    async def subscribe(self, topic: str, handler: MessageHandler) -> Result[None, MessagePlaneFacadeError]:
        topic_ok = self._validate_topic(topic)
        if isinstance(topic_ok, Err):
            return cast(Result[None, MessagePlaneFacadeError], topic_ok)
        if not callable(handler):
            return cast(Result[None, MessagePlaneFacadeError], Err(InvalidArgumentError("handler must be callable")))
        try:
            self._handlers[topic].append(handler)
            return Ok(None)
        except Exception as error:
            return cast(Result[None, MessagePlaneFacadeError], Err(error if isinstance(error, SdkError) else TransportError(str(error), op_name="message_plane.subscribe", topic=topic)))

    async def unsubscribe(self, topic: str, handler: MessageHandler | None = None) -> Result[int, MessagePlaneFacadeError]:
        topic_ok = self._validate_topic(topic)
        if isinstance(topic_ok, Err):
            return cast(Result[int, MessagePlaneFacadeError], topic_ok)
        if handler is not None and not callable(handler):
            return cast(Result[int, MessagePlaneFacadeError], Err(InvalidArgumentError("handler must be callable")))
        try:
            handlers = self._handlers.get(topic, [])
            if handler is None:
                count = len(handlers)
                self._handlers.pop(topic, None)
                return Ok(count)
            removed = 0
            remaining: list[MessageHandler] = []
            for item in handlers:
                if item is handler:
                    removed += 1
                else:
                    remaining.append(item)
            if remaining:
                self._handlers[topic] = remaining
            else:
                self._handlers.pop(topic, None)
            return Ok(removed)
        except Exception as error:
            return cast(Result[int, MessagePlaneFacadeError], Err(error if isinstance(error, SdkError) else TransportError(str(error), op_name="message_plane.unsubscribe", topic=topic)))


@dataclass
class _AsyncLoopState:
    loop_ref: weakref.ref[asyncio.AbstractEventLoop]
    sock: Any | None = None
    ctx: Any | None = None
    send_lock: asyncio.Lock | None = None
    pending: dict[str, asyncio.Future[JsonObject | None]] = field(default_factory=dict)
    recv_task: asyncio.Task[None] | None = None
    closed: bool = False


class MessagePlaneRpcClient:
    """Low-level async-first RPC helper client for message-plane integrations."""

    def __init__(self, *, plugin_id: str, endpoint: str, auth_token: str | None = None) -> None:
        self._plugin_id = str(plugin_id)
        self._endpoint = str(endpoint)
        self._auth_token = str(auth_token) if auth_token else ""
        try:
            self._tls = threading.local()
            self._lock = threading.Lock()
        except Exception:
            self._tls = None
            self._lock = None
        self._req_seq_iter = itertools.count(1)
        self._async_states: dict[int, _AsyncLoopState] = {}
        self._async_states_lock = threading.Lock()

    def _get_sock(self) -> Any | None:
        if zmq is None:
            return None
        if self._tls is not None:
            sock = getattr(self._tls, "sock", None)
            if sock is not None:
                return sock
        if self._lock is not None:
            with self._lock:
                if self._tls is not None:
                    cached = getattr(self._tls, "sock", None)
                    if cached is not None:
                        return cached
                ctx = zmq.Context() if self._tls is not None else zmq.Context.instance()
                if self._tls is not None:
                    try:
                        self._tls.ctx = ctx
                    except Exception:
                        pass
                sock = ctx.socket(zmq.DEALER)
                self._configure_sock(sock)
                if self._tls is not None:
                    try:
                        self._tls.sock = sock
                    except Exception:
                        pass
                return sock
        ctx = zmq.Context.instance()
        sock = ctx.socket(zmq.DEALER)
        self._configure_sock(sock)
        return sock

    def _configure_sock(self, sock: Any) -> None:
        if zmq is None:
            return
        ident = f"mp:{self._plugin_id}:{uuid.uuid4().hex}".encode("utf-8")
        for opt, val in (
            (getattr(zmq, "IDENTITY", None), ident),
            (getattr(zmq, "LINGER", None), 0),
            (getattr(zmq, "TCP_NODELAY", 1), 1),
            (getattr(zmq, "RCVBUF", None), 2 * 1024 * 1024),
            (getattr(zmq, "SNDBUF", None), 2 * 1024 * 1024),
            (getattr(zmq, "RCVHWM", None), 10000),
            (getattr(zmq, "SNDHWM", None), 10000),
        ):
            if opt is None:
                continue
            try:
                sock.setsockopt(opt, val)
            except Exception:
                pass
        try:
            sock.connect(self._endpoint)
        except Exception:
            pass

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
        dead_states: list[_AsyncLoopState] = []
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

    async def _get_async_sock(self) -> Any | None:
        loop = asyncio.get_running_loop()
        state = self._get_loop_state(loop)
        if state.sock is not None:
            return state.sock
        if zmq is None:
            return None
        try:
            import zmq.asyncio as zmq_asyncio  # type: ignore
        except Exception:
            return None
        ctx = zmq_asyncio.Context()
        sock = ctx.socket(zmq.DEALER)
        self._configure_sock(sock)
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
    ) -> asyncio.Task[None] | None:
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
                if ormsgpack is None:
                    continue
                try:
                    resp = ormsgpack.unpackb(bytes(resp_frame))
                except Exception:
                    continue
                if not isinstance(resp, dict):
                    continue
                resp_req_id = resp.get("req_id")
                if isinstance(resp_req_id, str) and resp.get("v") == 1 and isinstance(resp.get("ok"), bool):
                    waiter = state.pending.pop(resp_req_id, None)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(cast(JsonObject, resp))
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

    async def _request_until(
        self,
        *,
        op: str,
        args: JsonObject,
        timeout: float,
        deadline: float | None,
    ) -> JsonObject | None:
        if ormsgpack is None or zmq is None:
            return None
        loop = asyncio.get_running_loop()
        effective_deadline = deadline if deadline is not None else loop.time() + max(0.0, float(timeout))
        sock = await self._get_async_sock()
        if sock is None:
            return None
        req_id = self._next_req_id()
        req: dict[str, Any] = {"v": 1, "op": op, "req_id": req_id, "args": args, "from_plugin": self._plugin_id}
        if self._auth_token:
            req["_auth"] = self._auth_token
        try:
            raw = ormsgpack.packb(req)
        except Exception:
            return None
        state = self._get_loop_state(loop)
        send_lock = state.send_lock
        if send_lock is None:
            send_lock = asyncio.Lock()
            state.send_lock = send_lock
        waiter: asyncio.Future[JsonObject | None] = loop.create_future()
        cancelled = False
        try:
            if effective_deadline - loop.time() <= 0:
                return None
            async with asyncio.timeout_at(effective_deadline):
                async with send_lock:
                    if effective_deadline - loop.time() <= 0:
                        return None
                    # Register waiter only once ready to send so recv loop never polls for unsent requests.
                    state.pending[req_id] = waiter
                    try:
                        await sock.send(raw, flags=0, copy=False, track=False)
                    except BaseException:
                        state.pending.pop(req_id, None)
                        raise
                    self._ensure_async_recv_task(state, sock, loop)
                if effective_deadline - loop.time() <= 0:
                    return None
                return await waiter
        except asyncio.CancelledError:
            cancelled = True
            raise
        except (TimeoutError, Exception):
            return None
        finally:
            state.pending.pop(req_id, None)
            task = self._cancel_async_recv_task_if_idle(state)
            if not cancelled and task is not None:
                await asyncio.gather(task, return_exceptions=True)

    async def request(self, *, op: str, args: JsonObject, timeout: float) -> JsonObject | None:
        return await self._request_until(op=op, args=args, timeout=timeout, deadline=None)

    async def batch_request(self, requests: list[JsonObject], *, timeout: float = 5.0) -> list[JsonObject | None]:
        if not requests:
            return []
        use_direct = (
            "request" not in getattr(self, "__dict__", {})
            and type(self).request is MessagePlaneRpcClient.request
        )
        if not use_direct:
            # Preserve sequential ordering and exception boundaries for custom request() overrides.
            results: list[JsonObject | None] = []
            for item in requests:
                op = str(item.get("op", ""))
                args = item.get("args", {})
                args_obj = args if isinstance(args, dict) else {}
                results.append(await self.request(op=op, args=args_obj, timeout=timeout))
            return results
        loop = asyncio.get_running_loop()
        shared_deadline = loop.time() + max(0.0, float(timeout))
        tasks = []
        for item in requests:
            op = str(item.get("op", ""))
            args = item.get("args", {})
            args_obj = args if isinstance(args, dict) else {}
            tasks.append(
                self._request_until(
                    op=op,
                    args=args_obj,
                    timeout=timeout,
                    deadline=shared_deadline,
                )
            )
        return list(await asyncio.gather(*tasks))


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


_OK_NONE = Ok(None)

__all__ = ["MessagePlaneTransport", "MessageHandler", "MessagePlaneRpcClient", "format_rpc_error"]
