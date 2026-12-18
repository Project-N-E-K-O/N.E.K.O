"""Optional merged-loop handoff for turn checks and Agent → Main messages.

Session PUB/SUB stays on ZeroMQ: other subscribers can still listen and
large frames are decoded off the main loop. The plugin process independently
uses Main's PULL socket. Neither lane is replicated onto this channel.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import concurrent.futures
import contextvars
import logging
import os
import threading
from typing import Any, Literal
import weakref

import orjson

from utils.merged_runtime import MergedRuntime, current_merged_runtime, register_merged_request


logger = logging.getLogger(__name__)

# As with a NOBLOCK PUSH hitting its high-water mark, return False before
# admission so the ACK/retry or outbox owner keeps responsibility for it.
_MAX_PENDING = 1000
_WORKER_TIMEOUT_S = 1.0
_Role = Literal["main", "agent"]
Submit = Callable[[Coroutine[Any, Any, None]], asyncio.Task[None]]
_Receive = Callable[[dict[str, Any], Submit], bool]


class InProcessEventBus:
    """One paired local consumer per direction, scoped to a launcher run."""

    def __init__(self, runtime: MergedRuntime) -> None:
        self.runtime = weakref.ref(runtime)
        self.loop = asyncio.get_running_loop()
        self.endpoints: dict[_Role, InProcessEndpoint] = {}

    def connect(self, role: _Role, receive: _Receive) -> InProcessEndpoint:
        if role in self.endpoints:
            raise RuntimeError(f"Duplicate merged event receiver: {role}")
        endpoint = InProcessEndpoint(self, role, receive)
        self.endpoints[role] = endpoint
        return endpoint


class InProcessEndpoint:
    def __init__(self, bus: InProcessEventBus, role: _Role, receive: _Receive) -> None:
        self.bus = bus
        self.role = role
        self.receive = receive
        self._pending: set[asyncio.Task[None]] = set()
        self._worker_slots = threading.BoundedSemaphore(_MAX_PENDING)

    def _settled(self, task: asyncio.Task[None]) -> None:
        self._pending.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.debug("Merged %s handler failed (%s)", self.role, type(error).__name__)

    def _schedule(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        # The loop's ready queue preserves per-sender dispatch order. Do not
        # await a receiver inline: a turn-check handler may itself send an ACK.
        try:
            task = asyncio.create_task(coro, name=f"merged-event-{self.role}")
        except BaseException:
            coro.close()
            raise
        # True authorizes removal from the sender's outbox. Join the
        # destination's normal drain before acknowledging admission. Closing
        # a bridge must never introduce a shorter cancellation deadline.
        runtime = self.bus.runtime()
        if runtime is None:
            task.cancel()
            raise RuntimeError("Merged session ended")
        app, port, _server = runtime.services[self.role]
        if not register_merged_request(self.role, app=app, port=port, task=task):
            task.cancel()
            raise RuntimeError("Merged service no longer accepting events")
        self._pending.add(task)
        task.add_done_callback(self._settled)
        return task

    def _enqueue(self, payload: bytes) -> bool:
        runtime = self.bus.runtime()
        if runtime is None or not runtime.tasks or current_merged_runtime() is not runtime:
            return False
        if self.bus.endpoints.get(self.role) is not self:
            return False
        peer = self.bus.endpoints.get("agent" if self.role == "main" else "main")
        if peer is None or len(peer._pending) >= _MAX_PENDING:
            return False
        try:
            event = orjson.loads(payload)
            if not isinstance(event, dict):
                return False
            # A receiver must not inherit the speaker, trace or tool context
            # of its sender. The old receiver thread supplied a clean context.
            return contextvars.Context().run(peer.receive, event, peer._schedule)
        except Exception as exc:
            logger.debug("Merged event admission failed (%s)", type(exc).__name__)
            return False

    async def send(self, event: dict[str, Any]) -> bool:
        runtime = self.bus.runtime()
        if runtime is None or runtime.pid != os.getpid():
            return False
        try:
            # Preserve the exact wire snapshot and reject unserializable
            # values, including nested objects, before crossing loops.
            payload = orjson.dumps(event)
        except Exception:
            return False
        loop = self.bus.loop
        if asyncio.get_running_loop() is loop:
            return self._enqueue(payload)
        if not loop.is_running() or not self._worker_slots.acquire(blocking=False):
            return False

        accepted: concurrent.futures.Future[bool] = concurrent.futures.Future()

        def deliver() -> None:
            running = False
            result = False
            try:
                running = accepted.set_running_or_notify_cancel()
                if running:
                    result = self._enqueue(payload)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit, GeneratorExit)):
                    raise
                logger.warning("Merged event admission failed (%s)", type(exc).__name__)
            finally:
                # A queued payload holds its slot until this callback runs.
                # Return the slot before waking a worker that may immediately
                # retry. Once running, even a failed admission needs a receipt.
                self._worker_slots.release()
                if running:
                    accepted.set_result(result)

        try:
            loop.call_soon_threadsafe(deliver, context=contextvars.Context())
        except RuntimeError:
            self._worker_slots.release()
            return False

        receipt = asyncio.wrap_future(accepted)
        try:
            async with asyncio.timeout(_WORKER_TIMEOUT_S):
                return await asyncio.shield(receipt)
        except TimeoutError:
            # Only a callback that has not started can be withdrawn. A false
            # negative after admission would cause duplicate outbox delivery.
            if accepted.cancel():
                return False
            return await receipt
        finally:
            accepted.cancel()

    def close(self) -> None:
        """Stop admission. Already accepted work is owned by the service."""
        if self.bus.endpoints.get(self.role) is self:
            del self.bus.endpoints[self.role]


# Both services must see the same selection even if their startup hooks
# run at different times. Never match processes by environment alone.
_buses: weakref.WeakKeyDictionary[MergedRuntime, InProcessEventBus | None] = weakref.WeakKeyDictionary()


def merged_event_bus() -> InProcessEventBus | None:
    runtime = current_merged_runtime()
    if runtime is None or not {"main", "agent"}.issubset(runtime.services):
        return None
    if runtime not in _buses:
        mode = os.getenv("NEKO_AGENT_EVENT_TRANSPORT", "zmq").strip().lower()
        _buses[runtime] = InProcessEventBus(runtime) if mode == "inprocess" else None
    return _buses[runtime]
