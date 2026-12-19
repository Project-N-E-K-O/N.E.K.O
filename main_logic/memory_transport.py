# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Memory history POST transport for the sync connector.

HTTP is the default in every topology. NEKO_MEMORY_TRANSPORT=inprocess opts in
only when the launcher has published a ready, same-loop Memory application.
The ASGI route uses the same JSON, signing hooks and application middleware
as loopback HTTP. It never replays a request after entering the application.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from utils.http.internal_client import internal_service_event_hooks
from utils.merged_runtime import MergedRuntime, current_merged_runtime, get_merged_app, register_merged_request


logger = logging.getLogger(__name__)


class MemoryServiceTransport(Protocol):
    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response: ...


@dataclass(frozen=True, slots=True)
class LoopbackHttpMemoryTransport:
    """Keep the existing per-loop pool and request hook chain."""

    get_client: Callable[[], httpx.AsyncClient]

    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response:
        return await self.get_client().post(url, json=json, timeout=timeout)


class _NotDispatched(Exception):
    """The merged topology changed during request preparation."""


# A cancelled caller can leave an admitted request completing on the
# server, or a signing hook finishing cancellation before dispatch.
_pending: set[asyncio.Task] = set()


@dataclass(slots=True)
class _Request:
    app: Any
    port: int
    owner: MergedRuntime
    deadline: float
    admitted: bool = False
    withdrawn: bool = False
    _phase: str = "before_dispatch"
    _reported: bool = False

    def _isolated_task(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        _pending.add(task)
        task.add_done_callback(self._finished, context=contextvars.Context())
        return task

    def _finished(self, task: asyncio.Task) -> None:
        _pending.discard(task)
        if task.cancelled():
            return
        # Always retrieve late exceptions, even after the caller has gone.
        # The server failure can also end the client task with a protocol
        # error. Report the original type only, never its text or traceback.
        error = task.exception()
        if error is None or isinstance(error, _NotDispatched) or self._reported:
            return
        self._reported = True
        logger.warning("Memory history transport failed (phase=%s, type=%s)", self._phase, type(error).__name__)

    async def _serve(self, scope, receive, send) -> None:
        # ASGI apps can run background work after sending the final body.
        # HTTPX's ASGITransport waits for its app to return, so use a separate
        # server task and release the client when the wire response is complete.
        complete = asyncio.get_running_loop().create_future()
        started = False

        async def forward(message):
            nonlocal started
            await send(message)
            if message["type"] == "http.response.start":
                started = True
                self._phase = "after_headers"
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                if not complete.done():
                    self._phase = "after_response"
                    complete.set_result(None)

        async def dispatch():
            # Recheck after asynchronous signing, immediately before entering
            # the application. Even the same app and port can be reused by a
            # different launcher generation.
            if asyncio.get_running_loop().time() >= self.deadline:
                raise httpx.ConnectTimeout("Memory admission timed out")
            current = current_merged_runtime()
            if current is not None and current is not self.owner:
                raise httpx.ConnectError("Memory service generation changed")
            task = asyncio.current_task()
            if self.withdrawn or task is None or not register_merged_request(
                "memory", app=self.app, task=task, port=self.port,
            ):
                raise _NotDispatched
            self.admitted = True
            self._phase = "before_headers"
            await self.app(scope, receive, forward)

        server = self._isolated_task(dispatch(), "memory-history-asgi")
        try:
            await asyncio.wait((complete, server), return_when=asyncio.FIRST_COMPLETED)
            if complete.done():
                return
            if not self.admitted or server.cancelled():
                server.result()  # Propagate pre-dispatch failures or a server-side cancellation.
            if started:
                # An empty 2xx is a legitimate acknowledgement, a broken response is not.
                # Do not chain an application error that may include the private request.
                raise httpx.RemoteProtocolError("Incomplete Memory response") from None
            # Match Uvicorn's failure before headers. Never expose an app
            # exception as a pre-send connection error that could repeat a write.
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"Internal Server Error"})
        finally:
            if not self.admitted:
                server.cancel()

    async def send(self, url: str, body: dict, timeout: float) -> httpx.Response:
        # ASGITransport does not enforce HTTP deadlines. The caller bounds
        # its own wait below. A per-request client has no sockets or TLS
        # context and does not retain cookies across independent sessions.
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._serve),
            trust_env=False,
            event_hooks=internal_service_event_hooks(),
        ) as client:
            return await client.post(url, json=body, timeout=timeout)

    def withdraw(self, task: asyncio.Task) -> None:
        # Like an HTTP disconnect, cancellation after admission abandons
        # the reply, not the server-side write. Cancelling mid-append could
        # release the character's settle lock while a worker still writes.
        self.withdrawn = True
        task.cancel()


@dataclass(frozen=True, slots=True)
class InProcessMemoryTransport:
    app: Any
    port: int
    owner: MergedRuntime
    fallback: LoopbackHttpMemoryTransport

    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response:
        loop = asyncio.get_running_loop()
        request = _Request(self.app, self.port, self.owner, loop.time() + timeout)
        # Match the server task boundary: never inherit the calling role's
        # language, admission state, locks or other ContextVar overrides.
        task = request._isolated_task(request.send(url, json, timeout), "memory-history-request")
        try:
            done, _ = await asyncio.wait((task,), timeout=timeout)
        except asyncio.CancelledError:
            request.withdraw(task)
            raise
        if not done:
            request.withdraw(task)
            # Only a timeout before admission can safely rejoin the existing
            # write queue. An admitted application may already have appended.
            if not request.admitted:
                raise httpx.ConnectTimeout("Memory admission timed out", request=httpx.Request("POST", url))
            raise httpx.ReadTimeout("Memory response timed out", request=httpx.Request("POST", url))
        if task.cancelled():
            # Uvicorn cancelled its request on shutdown. Do not cancel
            # the entire sync connector or classify this as a safe retry.
            raise httpx.ReadError("Memory request cancelled", request=httpx.Request("POST", url))
        try:
            return task.result()
        except _NotDispatched:
            remaining = request.deadline - loop.time()
            if remaining <= 0:
                raise httpx.ConnectTimeout("Memory admission timed out", request=httpx.Request("POST", url))
            return await self.fallback.post(url, json=json, timeout=remaining)


def memory_history_transport(
    endpoint: str, port: int, get_client: Callable[[], httpx.AsyncClient],
) -> MemoryServiceTransport:
    fallback = LoopbackHttpMemoryTransport(get_client)
    if endpoint in {"cache", "settle"} and os.getenv("NEKO_MEMORY_TRANSPORT", "").strip().lower() == "inprocess":
        app = get_merged_app("memory", port=port)
        owner = current_merged_runtime()
        if owner is not None and callable(app):
            return InProcessMemoryTransport(app, port, owner, fallback)
    return fallback
