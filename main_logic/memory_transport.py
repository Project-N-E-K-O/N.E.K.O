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

The merged launcher selects direct delivery for a ready, same-loop Memory
application. Standalone services and NEKO_MEMORY_TRANSPORT=http use HTTP.
The ASGI route uses the same JSON, signing hooks and application middleware
as loopback HTTP. It never replays a request after entering the application.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2 as httpx

from utils.http.internal_client import internal_service_event_hooks
from utils.http.merged_transport import MergedRequest, NotDispatched, direct_enabled
from utils.merged_runtime import MergedRuntime, current_merged_runtime, get_merged_app


logger = logging.getLogger(__name__)


class MemoryServiceTransport(Protocol):
    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response: ...


@dataclass(frozen=True, slots=True)
class LoopbackHttpMemoryTransport:
    """Keep the existing per-loop pool and request hook chain."""

    get_client: Callable[[], httpx.AsyncClient]

    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response:
        return await self.get_client().post(url, json=json, timeout=timeout)


class _Request(MergedRequest):
    """History admission also bounds the asynchronous request signing step."""

    def __init__(self, app: Any, port: int, owner: MergedRuntime, deadline: float) -> None:
        super().__init__(app, port, owner, deadline, "memory")

    def _report_failure(self, error: BaseException) -> None:
        logger.warning("Memory history transport failed (phase=%s, type=%s)", self._phase, type(error).__name__)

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


@dataclass(frozen=True, slots=True)
class InProcessMemoryTransport:
    app: Any
    port: int
    owner: MergedRuntime
    fallback: LoopbackHttpMemoryTransport

    async def post(self, url: str, *, json: dict, timeout: float) -> httpx.Response:
        loop = asyncio.get_running_loop()
        request = _Request(self.app, self.port, self.owner, loop.time() + timeout)
        try:
            return await request.run(request.send(url, json, timeout), httpx.Request("POST", url))
        except NotDispatched:
            remaining = request.deadline - loop.time()
            if remaining <= 0:
                raise httpx.ConnectTimeout("Memory admission timed out", request=httpx.Request("POST", url))
            return await self.fallback.post(url, json=json, timeout=remaining)


def memory_history_transport(
    endpoint: str, port: int, get_client: Callable[[], httpx.AsyncClient],
) -> MemoryServiceTransport:
    fallback = LoopbackHttpMemoryTransport(get_client)
    if endpoint in {"cache", "settle"} and direct_enabled("memory"):
        app = get_merged_app("memory", port=port)
        owner = current_merged_runtime()
        if owner is not None and callable(app):
            return InProcessMemoryTransport(app, port, owner, fallback)
    return fallback
