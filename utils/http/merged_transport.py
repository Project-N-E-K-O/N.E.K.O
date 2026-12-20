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

"""ASGI delivery for trusted internal clients on the launcher's event loop."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

import httpx2 as httpx

from utils.merged_runtime import MergedRuntime, current_merged_runtime, get_merged_app, register_merged_request

logger = logging.getLogger(__name__)


class NotDispatched(Exception):
    """The merged topology changed during request preparation."""


# A cancelled caller can leave an admitted request completing on the
# server, or a signing hook finishing cancellation before dispatch.
pending_requests: set[asyncio.Task] = set()


@dataclass(slots=True)
class MergedRequest:
    app: Any
    port: int
    owner: MergedRuntime
    deadline: float | None
    service: str
    admitted: bool = False
    withdrawn: bool = False
    _phase: str = "before_dispatch"
    _reported: bool = False

    def _isolated_task(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name, context=contextvars.Context())
        pending_requests.add(task)
        task.add_done_callback(self._finished, context=contextvars.Context())
        return task

    def _finished(self, task: asyncio.Task) -> None:
        pending_requests.discard(task)
        if task.cancelled():
            return
        # Always retrieve late exceptions, even after the caller has gone.
        # The server failure can also end the client task with a protocol
        # error. Report the original type only, never its text or traceback.
        error = task.exception()
        if error is None or isinstance(error, NotDispatched) or self._reported:
            return
        self._reported = True
        self._report_failure(error)

    async def _serve(self, scope, receive, send) -> None:
        # ASGI apps can run background work after sending the final body.
        # HTTPX's ASGITransport waits for its app to return, so use a separate
        # server task and release the client when the wire response is complete.
        # HTTPX normalizes :80 away. The app normally gets the listener
        # port from Uvicorn, including when it verifies the request proof.
        if self.port == 80 and scope.get("server") == ("127.0.0.1", None):
            scope["server"] = ("127.0.0.1", self.port)
        complete = asyncio.get_running_loop().create_future()
        started = False
        remaining = None

        async def forward(message):
            nonlocal started, remaining
            if message["type"] == "http.response.start":
                await send(message)
                started = True
                self._phase = "after_headers"
                # The socket normally detects truncation. In particular an
                # empty 2xx may only acknowledge an actually empty response.
                if scope.get("method") != "HEAD" and message["status"] not in (204, 304):
                    for name, value in message.get("headers", ()):
                        if name.lower() == b"content-length":
                            remaining = int(value)
                return
            final = message["type"] == "http.response.body" and not message.get("more_body", False)
            if remaining is not None and message["type"] == "http.response.body":
                remaining -= len(message.get("body", b""))
                if remaining < 0 or (final and remaining):
                    raise httpx.RemoteProtocolError("Inconsistent service response length")
            await send(message)
            if final and not complete.done():
                self._phase = "after_response"
                complete.set_result(None)

        async def dispatch():
            # Recheck after asynchronous signing, immediately before entering
            # the application. Even the same app and port can be reused by a
            # different launcher generation.
            if self.deadline is not None and asyncio.get_running_loop().time() >= self.deadline:
                raise httpx.ConnectTimeout("Service admission timed out")
            current = current_merged_runtime()
            if current is not None and current is not self.owner:
                raise httpx.ConnectError("Merged service generation changed")
            task = asyncio.current_task()
            if self.withdrawn or task is None or not register_merged_request(
                self.service, app=self.app, task=task, port=self.port,
            ):
                raise NotDispatched
            self.admitted = True
            self._phase = "before_headers"
            await self.app(scope, receive, forward)

        server = self._isolated_task(dispatch(), f"merged-{self.service}-asgi")
        try:
            await asyncio.wait((complete, server), return_when=asyncio.FIRST_COMPLETED)
            if complete.done():
                return
            if not self.admitted or server.cancelled():
                server.result()  # Propagate pre-dispatch failures or a server-side cancellation.
            if started:
                # An empty 2xx is a legitimate acknowledgement, a broken response is not.
                # Do not chain an application error that may include the private request.
                raise httpx.RemoteProtocolError("Incomplete service response") from None
            # Match Uvicorn's failure before headers. Never expose an app
            # exception as a pre-send connection error that could repeat a write.
            await send({"type": "http.response.start", "status": 500, "headers": []})
            await send({"type": "http.response.body", "body": b"Internal Server Error"})
        finally:
            if not self.admitted:
                server.cancel()

    def _report_failure(self, error: BaseException) -> None:
        logger.warning(
            "Internal service request failed (service=%s, phase=%s, type=%s)",
            self.service, self._phase, type(error).__name__,
        )

    async def run(self, operation: Coroutine, request: httpx.Request) -> httpx.Response:
        """Bound client waiting without cancelling a write already owned by the server."""
        task = self._isolated_task(operation, f"merged-{self.service}-request")
        remaining = None if self.deadline is None else max(0, self.deadline - asyncio.get_running_loop().time())
        try:
            done, _ = await asyncio.wait((task,), timeout=remaining)
        except asyncio.CancelledError:
            self.withdraw(task)
            raise
        if not done:
            self.withdraw(task)
            if not self.admitted:
                raise httpx.ConnectTimeout("Service admission timed out", request=request)
            raise httpx.ReadTimeout("Service response timed out", request=request)
        if task.cancelled():
            raise httpx.ReadError("Service request cancelled", request=request)
        return task.result()

    def withdraw(self, task: asyncio.Task) -> None:
        # Abandon the reply. _serve only cancels work not yet admitted.
        self.withdrawn = True
        task.cancel()


def direct_enabled(service: str) -> bool:
    """Unknown values preserve the network path, as do explicit HTTP overrides."""
    modes = {"", "auto", "inprocess"}
    if os.getenv("NEKO_INTERNAL_HTTP_TRANSPORT", "auto").strip().lower() not in modes:
        return False
    return service != "memory" or os.getenv("NEKO_MEMORY_TRANSPORT", "auto").strip().lower() in modes


def _target(request: httpx.Request) -> tuple[MergedRuntime, str, Any, int] | None:
    # Only the launcher's actual IPv4 loopback listeners are eligible. Never
    # use direct ASGI for health probes, proxies, or streamed requests.
    url = request.url
    if (url.scheme != "http" or url.host != "127.0.0.1" or url.port == 0
            or url.username or url.password or url.path.rstrip("/") in {"/health", "/shutdown"}
            or request.extensions.get("neko.stream") or not isinstance(request.stream, httpx.ByteStream)):
        return None
    owner = current_merged_runtime()
    if owner is None or not owner.tasks:
        return None
    target_port = 80 if url.port is None else url.port
    for service, (app, port, _server) in owner.services.items():
        if (port == target_port and service in {"main", "memory", "agent"} and direct_enabled(service)
                and callable(app) and get_merged_app(service, port=port) is app):
            # This guard is local to direct delivery. An independent
            # plugin's HTTP pool is unrelated to service generations.
            pinned = request.extensions.get("neko.owner")
            if pinned is not None and pinned() is not owner:
                raise httpx.ConnectError("Merged service generation changed", request=request)
            return owner, service, app, port
    return None


class InternalServiceTransport(httpx.AsyncHTTPTransport):
    """Keep the HTTPX client, hooks, timeout options and network pool intact."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        target = _target(request)
        if target is not None:
            owner, service, app, port = target
            timeouts = request.extensions.get("timeout", {})
            timeout = timeouts.get("read")
            deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
            delivery = MergedRequest(app, port, owner, deadline, service)
            adapter = httpx.ASGITransport(app=delivery._serve)
            try:
                return await delivery.run(adapter.handle_async_request(request), request)
            except NotDispatched:
                # Only a refusal before ASGI admission is safe to send on HTTP.
                if deadline is not None:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise httpx.ConnectTimeout("Service admission timed out", request=request) from None
                    request.extensions["timeout"] = {
                        key: remaining if value is None else min(value, remaining)
                        for key, value in timeouts.items()
                    }
        return await super().handle_async_request(request)
